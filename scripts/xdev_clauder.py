"""经现有 xdev 队列连接 Windows ClaudeR；科学代码仍由 RStudio 执行。"""

import base64
import contextlib
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import uuid


def add_parser(sub):
    parser = sub.add_parser("rstudio", help="bind Windows ClaudeR, execute R, submit once and poll the same async job")
    parser.add_argument("action", choices=("bind", "execute", "submit", "poll", "result",
                                           "fanout-submit", "fanout-poll", "fanout-merge"))
    parser.add_argument("--state", required=True, help="durable local state directory for one Windows RStudio identity")
    parser.add_argument("--session-name")
    parser.add_argument("--port", type=int)
    parser.add_argument("--r-pid", type=int)
    parser.add_argument("--rstudio-pid", type=int)
    parser.add_argument("--request-id")
    parser.add_argument("--job-id")
    parser.add_argument("--code-file")
    parser.add_argument("--agent-id", default="xdev-rstudio-agent")
    parser.add_argument("--http-timeout", type=int, default=25)
    parser.add_argument("--wait", type=int, default=55)
    parser.add_argument("--contract", help="approved independent R member contract (fanout actions)")
    parser.add_argument("--run-id", help="immutable fanout run identity within this binding")
    parser.add_argument("--max-polls", type=int, default=8, help="maximum async status queries per fanout-poll invocation (1-32)")


def name(value, label):
    if not value or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", value):
        raise ValueError(f"{label}: use 1-80 letters, digits, underscores or hyphens")
    return value


def write_new(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def same_json(left, right):
    """Compare signed JSON values without Python's bool/int/float coercion."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(same_json(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(same_json(a, b) for a, b in zip(left, right))
    return left == right


def contains_json(record, expected):
    return isinstance(record, dict) and all(k in record and same_json(record[k], v)
                                             for k, v in expected.items())


def ps(value):
    return "'" + str(value).replace("'", "''") + "'"


def receipt_wire_script():
    """状态回执在 Windows 限长；完整 HTTP/JSON 原件不离开 Windows。"""
    return r'''
function Send-ClaudeReceipt([string]$FullPath) {
    $Info = Get-Item -LiteralPath $FullPath
    $WirePath = $FullPath + '.wire.json'
    $Text = [IO.File]::ReadAllText($FullPath)
    if ($Info.Length + 12 -le 65536) { 'XDEV_JSON ' + $Text; return }
    if (Test-Path -LiteralPath $WirePath) {
        if ((Get-Item -LiteralPath $WirePath).Length + 12 -gt 65536) { throw 'CLAUDER_WIRE_RECEIPT_TOO_LARGE' }
        'XDEV_JSON ' + [IO.File]::ReadAllText($WirePath); return
    }
    $Original = $Text | ConvertFrom-Json
    $Small = @{}
    foreach ($Key in @('status','request_id','payload_sha256','at_utc','transport','response_decoding','response_content_type')) {
        if ($null -ne $Original.$Key) { $Small[$Key] = ([string]$Original.$Key).Substring(0,[Math]::Min(512,([string]$Original.$Key).Length)) }
    }
    $Small.native_mcp_verified = $false
    $Small.http_seconds = $Original.http_seconds
    $Small.response = @{}
    if ($null -ne $Original.response) {
        foreach ($Key in @('status','job_id','success')) {
            $Value = $Original.response.$Key
            if ($Value -is [bool]) { $Small.response[$Key] = [bool]$Value }
            elseif ($null -ne $Value) { $Small.response[$Key] = ([string]$Value).Substring(0,[Math]::Min(512,([string]$Value).Length)) }
        }
        if ($null -ne $Original.response.progress) {
            $Small.response.progress = @{}
            foreach ($Key in @('stage','message','updated_at')) {
                $Value = [string]$Original.response.progress.$Key
                $Small.response.progress[$Key] = $Value.Substring(0,[Math]::Min(512,$Value.Length))
            }
        }
    }
    # ConvertTo-Json -Compress 的正文一行；不把巨大输出再拆成内存中的行数组。
    $Lines = 1
    for ($Position = 0; ($Position = $Text.IndexOf("`n", $Position)) -ge 0; $Position++) { $Lines++ }
    $Small.full_receipt = @{path=$FullPath; bytes=[long]$Info.Length; sha256=(Get-FileHash -LiteralPath $FullPath -Algorithm SHA256).Hash.ToLower(); lines=$Lines; location='WINDOWS_ONLY'}
    $Small.receipt_bounded = $true
    $Small.response.output_omitted = $true
    $Wire = $Small | ConvertTo-Json -Compress -Depth 8
    $Encoding = New-Object Text.UTF8Encoding($false)
    if ($Encoding.GetByteCount($Wire) + 12 -gt 65536) { throw 'CLAUDER_WIRE_RECEIPT_TOO_LARGE' }
    [IO.File]::WriteAllText(($WirePath + '.part'), $Wire, $Encoding)
    [IO.File]::Move(($WirePath + '.part'), $WirePath)
    'XDEV_JSON ' + $Wire
}
'''


def binding_script(binding):
    return r'''
$ErrorActionPreference = 'Stop'
$Port = PORT_VALUE
$ExpectedR = RPID_VALUE
$ExpectedStudio = SPID_VALUE
$ExpectedName = NAME_VALUE
$ExpectedBirth = BIRTH_VALUE
$DiscoveryFile = Join-Path $env:USERPROFILE ('.claude_r_sessions\' + $ExpectedName + '.json')
$Discovery = [IO.File]::ReadAllText($DiscoveryFile) | ConvertFrom-Json
$Headers = @{}
if ($Discovery.token) { $Headers['X-Clauder-Token'] = [string]$Discovery.token }
if ($Discovery.session_name -ne $ExpectedName -or [int]$Discovery.port -ne $Port -or [int]$Discovery.pid -ne $ExpectedR) { throw 'CLAUDER_DISCOVERY_IDENTITY_CHANGED' }
$IdentityStarted = [DateTime]::UtcNow
$PortPattern = '^\s*TCP\s+127\.0\.0\.1:' + $Port + '\s+\S+\s+LISTENING\s+(\d+)\s*$'
$Listeners = @(& "$env:WINDIR\System32\netstat.exe" -ano -p tcp | ForEach-Object { if ($_ -match $PortPattern) { [int]$Matches[1] } })
if ($Listeners.Count -ne 1 -or $Listeners[0] -ne $ExpectedR) { throw 'CLAUDER_LISTENER_IDENTITY_CHANGED' }
$RProcess = Get-Process -Id $ExpectedR -ErrorAction Stop
$Studio = Get-Process -Id $ExpectedStudio -ErrorAction Stop
if ($RProcess.ProcessName -notmatch '^rsession' -or $Studio.ProcessName -ne 'rstudio') { throw 'CLAUDER_RSTUDIO_PROCESS_CHANGED' }
$Birth = $RProcess.StartTime.ToUniversalTime().ToString('o')
if ($ExpectedBirth) {
    if ([Math]::Abs(([DateTime]::Parse($Birth)-[DateTime]::Parse($ExpectedBirth)).TotalMilliseconds) -gt 1) { throw 'CLAUDER_R_PID_REUSED' }
} else {
    # Windows 的创建父 PID 不变；首次核父子链，后续核同一 R 生命周期与监听归属。
    $Ancestry = Get-CimInstance Win32_Process -Filter ("ProcessId = " + $ExpectedR)
    if ($Ancestry.ParentProcessId -ne $ExpectedStudio) { throw 'CLAUDER_RSTUDIO_PARENT_CHANGED' }
}
$Url = 'http://127.0.0.1:' + $Port + '/'
# PS5.1 的 .Content 在缺 charset 时可能按 Latin-1 解码 JSON；原始 UTF-8 字节才是合同。
$ResponseUtf8 = New-Object Text.UTF8Encoding($false, $true)
$StatusResponse = Invoke-WebRequest -UseBasicParsing -Uri $Url -Headers $Headers -TimeoutSec 8
$Status = $ResponseUtf8.GetString($StatusResponse.RawContentStream.ToArray()) | ConvertFrom-Json
if (-not $Status.running -or $Status.session_name -ne $ExpectedName) { throw 'CLAUDER_HTTP_IDENTITY_CHANGED' }
$Identity = @{session_name=$ExpectedName; port=$Port; r_pid=$ExpectedR; rstudio_pid=$ExpectedStudio; r_birth_utc=$Birth; computer=$env:COMPUTERNAME; r_executable=$RProcess.Path; rstudio_executable=$Studio.Path; identity_seconds=([DateTime]::UtcNow-$IdentityStarted).TotalSeconds}
'''.replace("PORT_VALUE", str(binding["port"])).replace("RPID_VALUE", str(binding["r_pid"])).replace(
        "SPID_VALUE", str(binding["rstudio_pid"])).replace("NAME_VALUE", ps(binding["session_name"])).replace(
        "BIRTH_VALUE", ps(binding.get("r_birth_utc", "")))


def request_script(binding, request_id, payload, http_timeout):
    encoded = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
    digest = hashlib.sha256(base64.b64decode(encoded)).hexdigest()
    return binding_script(binding) + receipt_wire_script() + r'''
$RequestRoot = Join-Path $XRoot ('clauder-requests\' + BINDING_VALUE + '\' + REQUEST_VALUE)
$ReplyFile = Join-Path $RequestRoot 'RESPONSE.json'
$IntentFile = Join-Path $RequestRoot 'INTENT.json'
$PayloadBytes = [Convert]::FromBase64String(PAYLOAD_VALUE)
$Payload = [Text.Encoding]::UTF8.GetString($PayloadBytes) | ConvertFrom-Json
$Digest = DIGEST_VALUE
$Utf8 = New-Object Text.UTF8Encoding($false)
if (Test-Path -LiteralPath $IntentFile) {
    $Old = [IO.File]::ReadAllText($IntentFile) | ConvertFrom-Json
    if ($Old.payload_sha256 -ne $Digest) { throw 'CLAUDER_REQUEST_ID_REUSED_FOR_DIFFERENT_CODE' }
    if (Test-Path -LiteralPath $ReplyFile) {
        Send-ClaudeReceipt $ReplyFile
    } else {
        Emit @{status='UNKNOWN_PRIOR_HTTP_REQUEST'; request_id=REQUEST_VALUE; job_id=$Payload.job_id; resubmitted=$false}
    }
    exit 0
}
[IO.Directory]::CreateDirectory($RequestRoot) | Out-Null
$Intent = @{request_id=REQUEST_VALUE; payload_sha256=$Digest; identity=$Identity; at_utc=[DateTime]::UtcNow.ToString('o'); job_id=$Payload.job_id; check_job=$Payload.check_job}
$IntentBytes = $Utf8.GetBytes(($Intent | ConvertTo-Json -Compress -Depth 8))
$Claim = [IO.File]::Open($IntentFile, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read)
try { $Claim.Write($IntentBytes, 0, $IntentBytes.Length); $Claim.Flush() } finally { $Claim.Dispose() }
$Started = [DateTime]::UtcNow
try {
    $Response = Invoke-WebRequest -UseBasicParsing -Method Post -Uri $Url -Headers $Headers -Body $PayloadBytes -ContentType 'application/json; charset=utf-8' -TimeoutSec TIMEOUT_VALUE
    $ResponseBytes = $Response.RawContentStream.ToArray()
    [IO.File]::WriteAllBytes((Join-Path $RequestRoot 'HTTP_RESPONSE.body'), $ResponseBytes)
    $ResponseText = $ResponseUtf8.GetString($ResponseBytes)
    $Reply = $ResponseText | ConvertFrom-Json
    $Receipt = @{status='HTTP_RESPONSE'; request_id=REQUEST_VALUE; payload_sha256=$Digest; identity=$Identity; at_utc=[DateTime]::UtcNow.ToString('o'); http_seconds=([DateTime]::UtcNow-$Started).TotalSeconds; response=$Reply; transport='MAC_XDEV_WINDOWS_LOOPBACK_HTTP'; native_mcp_verified=$false; response_decoding='UTF8_RAW_CONTENT_STREAM'; response_content_type=[string]$Response.Headers['Content-Type']; legacy_content_differs=($ResponseText -cne $Response.Content)}
} catch {
    $Receipt = @{status='UNKNOWN_HTTP_OUTCOME'; request_id=REQUEST_VALUE; payload_sha256=$Digest; identity=$Identity; at_utc=[DateTime]::UtcNow.ToString('o'); http_seconds=([DateTime]::UtcNow-$Started).TotalSeconds; error=$_.Exception.Message; job_id=$Payload.job_id; resubmitted=$false}
}
$Saved = $Receipt | ConvertTo-Json -Compress -Depth 24
[IO.File]::WriteAllText(($ReplyFile + '.part'), $Saved, $Utf8)
[IO.File]::Move(($ReplyFile + '.part'), $ReplyFile)
Send-ClaudeReceipt $ReplyFile
'''.replace("BINDING_VALUE", ps(binding["binding_id"])).replace("REQUEST_VALUE", ps(request_id)).replace(
        "PAYLOAD_VALUE", ps(encoded)).replace("DIGEST_VALUE", ps(digest)).replace("TIMEOUT_VALUE", str(http_timeout))


_QUEUE_MARKER = re.compile(rb"XDEV_QUEUED id=([1-9][0-9]*)\r?\n")


def original_queue_id(directory):
    with (directory / "queue.stderr").open("rb") as stream:
        ids = {int(match[1]) for line in stream if (match := _QUEUE_MARKER.fullmatch(line))}
    if len(ids) != 1:
        raise ValueError("expected one original xdev queue ID in queue.stderr")
    job_id = ids.pop()
    saved = directory / "QUEUE.json"
    if saved.is_symlink():
        raise ValueError("aliased original queue receipt")
    if saved.exists():
        contents = saved.read_bytes()
        try:
            record = json.loads(contents.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            # Legacy write_new could stop mid-write after the original marker
            # was flushed. Accept only its exact correct-ID serialization prefix,
            # with either platform's text newline. Keep those original bytes.
            expected = json.dumps({"job_id": job_id}, ensure_ascii=False, indent=2) + "\n"
            candidates = (expected.encode("utf-8"), expected.replace("\n", "\r\n").encode("utf-8"))
            if any(len(contents) < len(full) and full.startswith(contents) for full in candidates):
                return job_id
            raise ValueError("damaged queue receipt is not an original-ID write prefix") from None
        recorded = record.get("job_id") if isinstance(record, dict) else None
        if type(recorded) is not int or recorded != job_id:
            raise ValueError("original queue receipt disagrees with queue.stderr")
    return job_id


def response_rows(stdout):
    return [json.loads(line[10:]) for line in stdout.split("\n") if line.startswith("XDEV_JSON ")]


@contextlib.contextmanager
def cache_lock(directory):
    """Only coordinate this request's local publication, never its remote wait."""
    path = directory / "CACHE.lock"
    if directory.is_symlink() or path.is_symlink():
        raise ValueError("aliased request cache")
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            if os.fstat(stream.fileno()).st_size == 0:
                stream.write(b"0"); stream.flush()
            deadline = time.monotonic() + 10
            while True:
                stream.seek(0)
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise BlockingIOError("original request cache publication is busy") from None
                    time.sleep(0.05)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                stream.seek(0); msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def cache_parts(directory):
    if directory.is_symlink():
        raise ValueError("aliased response cache")
    result = {}
    for name in ("RAW_TRANSPORT.json", "TRANSPORT.json", "RESPONSE.json"):
        path = directory / name
        if path.is_symlink():
            raise ValueError("aliased response cache member")
        if path.exists():
            result[name] = read(path)
    return result


def publish_cache_record(path, value, *, equivalent=same_json):
    """Publish whole bytes without replacing evidence; interrupted temps stay private."""
    path = Path(path)
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("aliased published record")
    fd, temporary = tempfile.mkstemp(prefix=".cache-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n"); stream.flush(); os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.is_symlink() or not equivalent(read(path), value):
                raise ValueError("concurrent response cache differs from original result") from None
        if hasattr(os, "O_DIRECTORY"):
            directory_fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        os.unlink(temporary)


def complete_cache(directory, expected, elapsed):
    """Validate every existing part before filling missing parts, preserving bytes."""
    parts = cache_parts(directory)
    for name in ("RAW_TRANSPORT.json", "TRANSPORT.json"):
        if name in parts and not contains_json(parts[name], expected):
            raise ValueError("cached transport disagrees with original xdev result")
    raw = parts.get("RAW_TRANSPORT.json")
    if raw is None:
        metadata = parts.get("TRANSPORT.json", {})
        raw = {**expected, "elapsed_seconds": metadata.get("elapsed_seconds", elapsed),
               "at_utc": metadata.get("at_utc", datetime.now(timezone.utc).isoformat())}
    # Keep the raw receipt even when the application JSON cannot be decoded.
    try:
        rows = response_rows(expected["stdout"])
    except (ValueError, TypeError):
        if not parts:
            directory.mkdir(exist_ok=True)
            publish_cache_record(directory / "RAW_TRANSPORT.json", raw)
        raise
    if "TRANSPORT.json" in parts and not same_json(parts["TRANSPORT.json"].get("rows"), rows):
        raise ValueError("cached rows disagree with original xdev result")
    if "RESPONSE.json" in parts and (len(rows) != 1 or not same_json(parts["RESPONSE.json"], rows[0])):
        raise ValueError("cached response disagrees with original xdev result")
    transport = parts.get("TRANSPORT.json", {**raw, "rows": rows})
    values = {"RAW_TRANSPORT.json": raw, "TRANSPORT.json": transport}
    if len(rows) == 1:
        values["RESPONSE.json"] = rows[0]
    directory.mkdir(exist_ok=True)
    for name, value in values.items():
        if name not in parts:
            publish_cache_record(directory / name, value)
    return transport


def cache_target(directory, expected, *, default_late):
    """Select one archive without turning a partial original into a second response."""
    parts = cache_parts(directory)
    late = directory / "late-result"
    late_parts = cache_parts(late)
    if "RESPONSE.json" in parts and "RESPONSE.json" in late_parts:
        raise ValueError("ambiguous original response archives")
    pending = {"queue_id": expected["queue_id"], "returncode": 124, "stdout": "", "stderr": ""}
    recorded = [parts[name] for name in ("RAW_TRANSPORT.json", "TRANSPORT.json") if name in parts]
    old_wait = (recorded and "RESPONSE.json" not in parts
                and all(contains_json(row, pending) for row in recorded)
                and ("TRANSPORT.json" not in parts or same_json(parts["TRANSPORT.json"].get("rows"), [])))
    try:
        rows = response_rows(expected["stdout"])
    except (ValueError, TypeError):
        if late_parts or (parts and not old_wait):
            raise
        # Let complete_cache preserve the first undecodable raw receipt.
        return late if old_wait or default_late or late.exists() else directory
    for existing in ([late_parts] if old_wait else [parts, late_parts]):
        for name in ("RAW_TRANSPORT.json", "TRANSPORT.json"):
            if name in existing and not contains_json(existing[name], expected):
                raise ValueError("cached transport disagrees with original xdev result")
        if "TRANSPORT.json" in existing and not same_json(existing["TRANSPORT.json"].get("rows"), rows):
            raise ValueError("cached rows disagree with original xdev result")
        if "RESPONSE.json" in existing and (len(rows) != 1 or not same_json(existing["RESPONSE.json"], rows[0])):
            raise ValueError("cached response disagrees with original xdev result")
    if "RESPONSE.json" in parts:
        return directory
    if late_parts:
        return late
    if parts and not old_wait:
        return directory
    return late if old_wait or default_late or late.exists() else directory


def save_response(directory, rc, stdout, stderr, queue_id, elapsed):
    expected = {"returncode": rc, "stdout": stdout, "stderr": stderr, "queue_id": queue_id}
    with cache_lock(directory):
        # An observer can finish publication after run_ps returns and before
        # invoke saves. Use that same archive; preserve an earlier WAITING record.
        pending = rc == 124 and not stdout and not stderr
        target = directory if pending else cache_target(directory, expected, default_late=False)
        return complete_cache(target, expected, elapsed)


def invoke(directory, script, http_timeout, wait):
    import xdev_core as core
    with (directory / "queue.stderr").open("x", encoding="utf-8") as journal:
        (directory / "request.ps1").write_text(script, encoding="utf-8")

        def record_queue_id(job_id):
            if type(job_id) is not int or job_id <= 0:
                raise ValueError("expected a positive xdev queue ID")
            journal.write(f"XDEV_QUEUED id={job_id}\n")
            journal.flush()
            os.fsync(journal.fileno())
            publish_cache_record(directory / "QUEUE.json", {"job_id": job_id})

        began = time.monotonic()
        rc, out, err, queue_id = core.run_ps(script, timeout=http_timeout + 20,
                                             wait=wait, on_queued=record_queue_id)
        if original_queue_id(directory) != queue_id:
            raise ValueError("returned xdev queue ID disagrees with original receipt")
    return save_response(directory, rc, out, err, queue_id, time.monotonic() - began)


def reconcile(directory):
    """只读取原队列回执；不会把原 HTTP 请求再次入队。"""
    import xdev_core as core
    q = original_queue_id(directory)
    result = core.wbagent.read_result(q)
    if result is None:
        return {"returncode": 124, "queue_id": q, "rows": []}
    output = base64.b64decode(result["out"]).decode("utf-8", "replace").replace("\r\n", "\n")
    error = base64.b64decode(result["err"]).decode("utf-8", "replace").replace("\r\n", "\n")
    rc = int(result["rc"])
    expected = {"queue_id": q, "returncode": rc, "stdout": output, "stderr": error}
    with cache_lock(directory):
        target = cache_target(directory, expected, default_late=True)
        return complete_cache(target, expected, 0.0)


def publish_binding(state, result):
    """Live and recovered binds share the same success and publication boundary."""
    rows = result.get("rows", [])
    if (type(result.get("returncode")) is not int or result["returncode"] != 0
            or len(rows) != 1 or rows[0].get("status") != "BOUND"):
        return
    identity = rows[0].get("identity")
    if not isinstance(identity, dict):
        raise ValueError("successful bind has no identity")
    binding = {**read(state / "BIND_INTENT.json"), **identity}
    publish_cache_record(state / "BINDING.json", binding)


def terminal_outcome(row, job_id):
    """Keep outcome/identity; request timestamps and transport timing may vary."""
    if not isinstance(row, dict) or row.get("status") != "HTTP_RESPONSE":
        raise ValueError("invalid original terminal receipt")
    response = row.get("response")
    if not isinstance(response, dict) or response.get("status") != "complete":
        raise ValueError("invalid original terminal outcome")
    metadata = response.get("metadata")
    for source in (row, response, metadata if isinstance(metadata, dict) else {}):
        if "job_id" in source and not same_json(source["job_id"], job_id):
            raise ValueError("terminal belongs to a different original job")
    outcome = {"job_id": job_id, "response": response}
    if "identity" in row:
        if not isinstance(row["identity"], dict):
            raise ValueError("invalid original terminal identity")
        outcome["identity"] = {k: v for k, v in row["identity"].items() if k != "identity_seconds"}
    if "full_receipt" in row:
        # Omitted output cannot be declared equal from status/success alone.
        outcome["full_receipt"] = row["full_receipt"]
    return outcome


def terminal_request(state, request_id, job_id):
    """Bind a saved observation to this job without inventing a new request."""
    request_id = name(request_id, "original terminal request-id")
    directory = state / "requests" / request_id
    intent_path = directory / "INTENT.json"
    if directory.parent.is_symlink() or directory.is_symlink() or intent_path.is_symlink():
        raise ValueError("aliased terminal request")
    intent = read(intent_path)
    if (not isinstance(intent, dict) or not same_json(intent.get("request_id"), request_id)
            or not same_json(intent.get("job_id"), job_id) or intent.get("action") not in ("poll", "submit")):
        raise ValueError("terminal request does not belong to this original job")
    payload = intent.get("payload")
    if payload is not None:
        required = {"check_job": job_id} if intent["action"] == "poll" else {"job_id": job_id, "async": True}
        if (not contains_json(payload, required)
                or (intent["action"] == "poll" and not same_json(payload, required))):
            raise ValueError("terminal request payload belongs to a different job")
    if intent["action"] == "submit":
        submit = read(state / "jobs" / job_id / "SUBMIT_INTENT.json")
        if not same_json(submit.get("request_id"), request_id):
            raise ValueError("terminal does not come from the original submission")
        if "code_sha256" in submit:
            code = payload.get("code") if isinstance(payload, dict) else None
            if not isinstance(code, str) or not same_json(submit["code_sha256"], hashlib.sha256(code.encode("utf-8")).hexdigest()):
                raise ValueError("terminal submission differs from the original code claim")
    return directory, intent


def cached_terminal(state, job_id):
    """Authenticate the old terminal through its original signed queue result."""
    path = state / "jobs" / job_id / "TERMINAL.json"
    if path.is_symlink():
        raise ValueError("aliased original terminal")
    saved = read(path)
    outcome = terminal_outcome(saved, job_id)
    pending = {"returncode": 124, "rows": [], "stderr": "Original terminal provenance is unavailable or ambiguous"}
    request_id = saved.get("request_id")
    if request_id is None:
        # Older rows may omit request_id. Inspect only this binding's archives;
        # a matching local copy selects a candidate but never authenticates it.
        candidates = []
        request_root = state / "requests"
        if request_root.is_symlink():
            raise ValueError("aliased terminal request root")
        if not request_root.is_dir():
            return pending
        for directory in sorted(request_root.iterdir()):
            if not directory.is_dir() or directory.is_symlink():
                continue
            try:
                candidate, _ = terminal_request(state, directory.name, job_id)
            except (OSError, ValueError):
                continue
            for archive in (candidate, candidate / "late-result"):
                source = archive / "RESPONSE.json"
                if not source.is_file() or source.is_symlink() or archive.is_symlink():
                    continue
                try:
                    matched = same_json(terminal_outcome(read(source), job_id), outcome)
                except (OSError, ValueError):
                    continue
                if matched:
                    candidates.append(directory.name)
        if len(candidates) != 1:
            return pending
        request_id = candidates[0]
    try:
        directory, intent = terminal_request(state, request_id, job_id)
        result = reconcile(directory)
    except FileNotFoundError:
        return pending
    if result.get("returncode") == 124:
        return result
    rows = result.get("rows", [])
    if type(result.get("returncode")) is not int or result["returncode"] != 0 or len(rows) != 1:
        raise ValueError("original queue result does not confirm the cached terminal")
    row = rows[0]
    if not same_json(terminal_outcome(row, job_id), outcome):
        raise ValueError("cached terminal disagrees with original signed outcome")
    if "request_id" in row and not same_json(row["request_id"], request_id):
        raise ValueError("signed terminal belongs to a different original request")
    payload = intent.get("payload")
    digest_matches = False
    if "payload_sha256" in row:
        if not isinstance(payload, dict):
            raise ValueError("signed terminal payload has no original intent")
        digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()
        if not same_json(row["payload_sha256"], digest):
            raise ValueError("signed terminal payload differs from original request")
        digest_matches = True
    response = row["response"]
    metadata = response.get("metadata")
    if not digest_matches and not any(same_json(source.get("job_id"), job_id)
                                      for source in (row, response, metadata or {}) if isinstance(source, dict)):
        return pending
    identity = row.get("identity")
    binding = read(state / "BINDING.json")
    if isinstance(identity, dict) and any(k != "identity_seconds" and k in binding
                                        and not same_json(v, binding[k]) for k, v in identity.items()):
        raise ValueError("signed terminal belongs to a different RStudio binding")
    return result


def report(state, action, result, job_id=None):
    if result["returncode"] == 0 and len(result.get("rows", [])) == 1:
        row = result["rows"][0]
        response = row.get("response", {})
        if action in ("poll", "result") and job_id and response.get("status") == "complete":
            terminal = state / "jobs" / job_id / "TERMINAL.json"
            terminal_outcome(row, job_id)
            publish_cache_record(terminal, row, equivalent=lambda old, new:
                                 same_json(terminal_outcome(old, job_id), terminal_outcome(new, job_id)))
        print("XDEV_JSON " + json.dumps(row, ensure_ascii=False))
        status = response.get("status", row.get("status", "UNKNOWN"))
        print(f"XDEV_RSTUDIO {status} job_id={job_id or '-'}")
        if row.get("status", "").startswith("UNKNOWN"):
            return 124
        if response.get("success") is False or response.get("status") == "not_found":
            return 3
    else:
        print(f"XDEV_RSTUDIO WAITING_OR_FAILED queue_id={result.get('queue_id')} rc={result['returncode']}")
        if result.get("stderr"):
            print(result["stderr"], file=sys.stderr)
    return result["returncode"]


def run(args):
    state = Path(args.state).expanduser().resolve()
    if not 1 <= args.http_timeout <= 35 or not 0 <= args.wait <= 55:
        raise ValueError("HTTP timeout must be 1-35 seconds and local wait 0-55 seconds")
    if args.action.startswith("fanout-"):
        import xdev_fanout
        return xdev_fanout.run(args)
    if args.action == "bind":
        for key in ("session_name", "port", "r_pid", "rstudio_pid"):
            if not getattr(args, key):
                raise ValueError(f"bind requires --{key.replace('_', '-')}")
        name(args.session_name, "session-name")
        if not 1024 <= args.port <= 65535 or min(args.r_pid, args.rstudio_pid) <= 0:
            raise ValueError("invalid target port or PID")
        state.mkdir(parents=True, exist_ok=False)
        binding = {"session_name": args.session_name, "port": args.port, "r_pid": args.r_pid,
                   "rstudio_pid": args.rstudio_pid, "binding_id": uuid.uuid4().hex}
        write_new(state / "BIND_INTENT.json", binding)
        directory = state / "requests" / "bind"
        directory.mkdir(parents=True)
        result = invoke(directory, binding_script(binding) + "\nEmit @{status='BOUND'; identity=$Identity}\n", args.http_timeout, args.wait)
        publish_binding(state, result)
        return report(state, args.action, result)
    if args.action == "result":
        request_id = name(args.request_id, "request-id")
        directory = state / "requests" / request_id
        result = reconcile(directory)
        if request_id == "bind":
            publish_binding(state, result)
        intent = directory / "INTENT.json"
        job_id = read(intent).get("job_id") if intent.exists() else None
        return report(state, args.action, result, job_id)
    binding = read(state / "BINDING.json")
    if args.action == "poll":
        job_id = name(args.job_id, "job-id")
        if not (state / "jobs" / job_id / "SUBMIT_INTENT.json").exists():
            raise ValueError("Unknown job for this binding; preserve the original submit state")
        terminal = state / "jobs" / job_id / "TERMINAL.json"
        if terminal.is_symlink():
            raise ValueError("aliased original terminal")
        if terminal.exists():
            return report(state, args.action, cached_terminal(state, job_id), job_id)
        payload = {"check_job": job_id}
        request_id = name(args.request_id or ("poll-" + uuid.uuid4().hex), "request-id")
    else:
        request_id = name(args.request_id, "request-id")
        if not args.code_file:
            raise ValueError("execute/submit require --code-file")
        code = Path(args.code_file).read_text(encoding="utf-8")
        if not code.strip():
            raise ValueError("Empty R script")
        payload = {"code": code, "agent_id": args.agent_id}
        job_id = None
        if args.action == "submit":
            job_id = name(args.job_id, "job-id")
            payload.update({"async": True, "job_id": job_id})
            job_dir = state / "jobs" / job_id
            job_dir.mkdir(parents=True, exist_ok=False)
            write_new(job_dir / "SUBMIT_INTENT.json", {"request_id": request_id,
                      "code_sha256": hashlib.sha256(code.encode("utf-8")).hexdigest()})
    directory = state / "requests" / request_id
    directory.mkdir(parents=True, exist_ok=False)
    write_new(directory / "INTENT.json", {"action": args.action, "job_id": job_id,
              "request_id": request_id, "payload": payload, "at_utc": datetime.now(timezone.utc).isoformat()})
    result = invoke(directory, request_script(binding, request_id, payload, args.http_timeout), args.http_timeout, args.wait)
    return report(state, args.action, result, job_id)
