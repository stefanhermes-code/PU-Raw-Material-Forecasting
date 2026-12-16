"""Supervised, archive-first report intake for daily and exact-file weekly delivery.

No browser session or detached desktop service is required. Each job owns its private
loopback engine and shuts down only that engine. Originals are verified before parsing.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
import importlib.util
import json
import hashlib
import os
from pathlib import Path
import re
import socket
import sys
import threading
import time

import requests


def safe_error(exc) -> str:
    text = re.sub(r'(?i)(postgres(?:ql)?(?:\+\w+)?://)[^\s@]+@', r'\1<redacted>@', str(exc))
    return re.sub(r'sk-[A-Za-z0-9_\-]+', '<redacted>', text)[:1000]


@contextmanager
def managed_engine(database_url: str, raw_root: Path, *, timeout: float = 30, app_factory=None):
    """A private service whose readiness and lifetime belong to this job, not a PID file."""
    os.environ['ENGINE_HOUSEKEEPING'] = '0'
    os.environ['FORECAST_WARM_UP'] = '0'
    if app_factory is None:
        from app.main import create_app
        app_factory = create_app
    application = app_factory(database_url=database_url, raw_root=raw_root)
    import uvicorn
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(application, host='127.0.0.1', port=port,
        log_level='warning', access_log=False))
    failure = []
    def serve():
        try: server.run()
        except BaseException as exc: failure.append(exc)
    thread = threading.Thread(target=serve, name='scheduled-report-engine', daemon=True)
    thread.start()
    url = f'http://127.0.0.1:{port}'
    try:
        deadline = time.monotonic() + timeout
        while not server.started:
            if not thread.is_alive():
                raise RuntimeError('Report engine stopped during startup: ' + safe_error(failure[0] if failure else 'no reason'))
            if time.monotonic() >= deadline:
                raise RuntimeError(f'Report engine was not ready within {timeout:g} seconds')
            time.sleep(.05)
        # Readiness is a lightweight health check, not three potentially long market-data reads.
        answer = requests.get(url + '/health', timeout=5)
        answer.raise_for_status()
        if answer.json().get('status') != 'ok':
            raise RuntimeError('Report engine did not report healthy')
        yield url
    finally:
        server.should_exit = True
        thread.join(timeout=8)
        factory = getattr(application.state, 'session_factory', None)
        if factory is not None and not thread.is_alive():
            factory.kw['bind'].dispose()
        if thread.is_alive():
            raise RuntimeError('Report engine did not shut down cleanly')


def process_reports(project: Path, url: str, *, file: Path | None = None,
                    data_dir: Path | None = None) -> dict:
    from raw_material_forecasting import document_reader, document_round, price_import, intelligence_watch, secrets_file
    from raw_material_forecasting.market_data_engine_client import MarketDataEngineClient
    secrets_file.load()
    folders = intelligence_watch.folders(config=project / intelligence_watch.CONFIG, project=project)
    if file is not None:
        file = file.resolve(strict=True)
        # Exact-file delivery uses the report family's existing explicit rights decision.
        family = next(f for f in folders if f.name == 'Global Pricing Report for Import')
        folders = [intelligence_watch.Watched(name=family.name, kind='monitor', path=file.parent,
            literal_files=(file,), rights_class=family.rights_class)]
    client = MarketDataEngineClient(url, timeout=10, data_timeout=120)
    outcome = document_round.run(data_dir=data_dir or project / 'data/market_intelligence',
        folders=folders, send_original=client.keep_original,
        send_events=lambda family, events: client.send_intelligence(family, events),
        send_prices=client.send_import, document_reader=document_reader, price_import=price_import)
    result = asdict(outcome)
    verified = []
    for item in outcome.original_documents:
        content = client.original_document(item['content_hash'])
        if len(content) != item['byte_size']:
            raise RuntimeError('The archived original readback has a different byte count')
        verified.append(item['content_hash'])
    result['archive_readback_verified'] = len(verified) == outcome.originals
    result['verified_original_hashes'] = verified
    # An exact-file job must never report completion without finding its requested original.
    if file is not None and (outcome.originals != 1 or outcome.original_documents[0]['content_hash'] != hashlib.sha256(file.read_bytes()).hexdigest()):
        raise RuntimeError('The requested weekly report was not archived exactly once')
    return result


def collect_markets(project: Path, url: str) -> int:
    script = project / 'scripts/collect_step6_background.py'
    spec = importlib.util.spec_from_file_location('scheduled_market_collection', script)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    os.environ['STEP6_SKIP_DOCUMENTS'] = '1'
    return int(module.main(['--engine-url', url]) or 0)


def write_status(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(payload, indent=2, default=str), encoding='utf-8')
    temporary.replace(path)


def execute(project: Path, database_url: str, *, reports_only=False, file=None,
            data_dir=None, status_file: Path) -> int:
    status = dict(started_at=datetime.now(timezone.utc).isoformat(), state='RUNNING',
                  reports_only=reports_only, file=str(file) if file else None)
    write_status(status_file, status)
    try:
        with managed_engine(database_url, status_file.parent / 'report-raw') as url:
            status['reports'] = process_reports(project, url, file=file, data_dir=data_dir)
            reports = status['reports']
            failed = bool(reports['unreadable'] or reports['held_back'] or reports['missing']
                          or not reports['archive_readback_verified'])
            # Preserve the report result even if the larger market collection later fails.
            write_status(status_file, status)
            market_exit = 0 if reports_only else collect_markets(project, url)
            status.update(state='ATTENTION' if failed or market_exit else 'SUCCESS', market_exit=market_exit)
        return 1 if status['state'] != 'SUCCESS' else 0
    except Exception as exc:
        status.update(state='FAILED', error_type=type(exc).__name__, error=safe_error(exc))
        return 1
    finally:
        status['finished_at'] = datetime.now(timezone.utc).isoformat()
        write_status(status_file, status)
        print(json.dumps(status, default=str), flush=True)


def configured_database() -> str:
    config = Path(os.environ.get('LOCALAPPDATA', '')) / 'HTCGlobal/PUForecast/database.env'
    # Read in Python: shell expansion must never modify punctuation in a credential.
    settings = dict(line.split('=', 1) for line in config.read_text(encoding='utf-8-sig').splitlines()
                    if '=' in line and not line.lstrip().startswith('#'))
    url = settings.get('DATABASE_URL', '').strip().strip('"').strip("'")
    if not url.startswith('postgresql'):
        raise RuntimeError('A permanent Forecasting database connection is not configured')
    os.environ['DATABASE_URL'] = url
    return url


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reports-only', action='store_true', default=os.environ.get('PUFORECAST_REPORTS_ONLY') == '1')
    parser.add_argument('--file', type=Path, default=os.environ.get('PUFORECAST_REPORT_FILE'))
    parser.add_argument('--data-dir', type=Path, default=os.environ.get('PUFORECAST_REPORT_DATA_DIR'))
    parser.add_argument('--status-file', type=Path, default=Path(os.environ.get('PUFORECAST_REPORT_STATUS_FILE') or str(Path(os.environ.get('LOCALAPPDATA', '.')) / 'HTCGlobal/PUForecast/Report_Intake_Status.json')))
    args = parser.parse_args(argv)
    project = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(project / 'market_data_engine'))
    try:
        url = configured_database()
        os.environ['ENGINE_HOUSEKEEPING'] = '0'
        os.environ['FORECAST_WARM_UP'] = '0'
        # Existing migrations are idempotent; use the same database as the job itself.
        from alembic.config import Config
        from alembic import command
        config = Config(str(project / 'market_data_engine/alembic.ini'))
        config.set_main_option('script_location', str(project / 'market_data_engine/migrations'))
        config.set_main_option('path_separator', 'os')
        config.set_main_option('prepend_sys_path', str(project / 'market_data_engine'))
        command.upgrade(config, 'head')
        return execute(project, url, reports_only=args.reports_only or args.file is not None,
            file=args.file, data_dir=args.data_dir, status_file=args.status_file)
    except Exception as exc:
        failure = dict(state='FAILED', error_type=type(exc).__name__, error=safe_error(exc),
                       finished_at=datetime.now(timezone.utc).isoformat())
        write_status(args.status_file, failure)
        print(json.dumps(failure), flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
