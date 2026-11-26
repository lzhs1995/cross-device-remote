#!/usr/bin/env python3
"""Bounded offline checks; no real profile, queue, Windows host or Mplus."""
import ast
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent


def main():
    for path in ROOT.rglob('*.py'):
        if '.git' not in path.parts:
            ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    with tempfile.TemporaryDirectory(prefix='xdev-check-') as tmp:
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        commands = [[sys.executable, '-B', str(ROOT / 'scripts' / name)] for name in
                    ['test_advertise.py', 'test_clauder.py', 'test_health.py', 'test_init.py', 'test_install.py',
                     'test_mplus_batch.py', 'test_mplus_batch_boundaries.py', 'test_mplus_cli_limits.py', 'test_mplus_native.py',
                     'test_public.py',
                     'test_transfer_concurrency.py', 'test_zip_binding.py', 'test_push_shared_delete.py', 'test_push_recovery.py', 'test_push_cleanup_interleaving.py',
                     'test_push_bytes_contract.py', 'test_push_cleanup_trace.py', 'test_push_metadata_contract.py',
                     'test_push_receipt_callback.py',
                     'test_task_lifecycle.py', 'test_task_cli.py', 'test_file_entry_bom.py', 'test_enqueue_concurrency.py', 'test_fanout.py', 'test_control.py',
                     'test_result_publication.py']]
        commands.append([sys.executable, '-B', str(ROOT / 'scripts/test_result_read.py'),
                         str(ROOT / 'scripts/xdev_core.py'), str(Path(tmp) / 'receipt.json')])
        commands.append([sys.executable, '-B', str(ROOT / 'scripts/check_public.py')])
        if os.name == 'nt':
            commands.append([sys.executable, '-B', str(ROOT / 'scripts/test_windows_worker.py')])
        for command in commands:
            print('CHECK', Path(command[2]).name, flush=True)
            subprocess.run(command, cwd=ROOT, env=env, check=True, timeout=240)
    print('XDEV_OFFLINE_CHECK_PASS')


if __name__ == '__main__':
    main()
