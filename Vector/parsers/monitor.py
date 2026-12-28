import argparse
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from logging.handlers import RotatingFileHandler

ROOT = Path(__file__).resolve().parent
PARSERS = [
    'parser_bauman.py', 'sfu_parser.py', 'tgu_parser.py',
    'parser_itmo.py', 'parser_spbgu.py', 'mai_parser.py',
    'parser_samara.py', 'mirea_parser.py', 'tusur_parser.py',
    'mospolytech_parser.py', 'mpei_parser.py',
    'parser_nngu.py', 'parser_urfu.py', 'hse.py', 'vlgu_parser.py',
]
LEGACY = {'parser_bauman.py', 'sfu_parser.py', 'tgu_parser.py',
          'parser_itmo.py', 'parser_spbgu.py'}


def run_cycle(write, timeout):
    success = errors = 0
    for name in PARSERS:
        live = write
        command = [sys.executable, '-u', str(ROOT / name)]
        if live:
            command.append('--write')
        elif name not in LEGACY:
            command.append('--dry-run')
        logging.info('%s: %s', name, 'WRITE' if live else 'DRY RUN')
        try:
            with (ROOT / 'monitor_parsers.log').open('a', encoding='utf-8') as output:
                output.write(f'\n--- {time.strftime("%Y-%m-%d %H:%M:%S")} {name} ---\n')
                output.flush()
                subprocess.run(command, cwd=ROOT, stdin=subprocess.DEVNULL,
                               stdout=output, stderr=subprocess.STDOUT,
                               timeout=timeout, check=True,
                               env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
            success += 1
            logging.info('%s: завершён без ошибки процесса', name)
        except (OSError, subprocess.SubprocessError) as exc:
            errors += 1
            logging.error('%s: %s', name, type(exc).__name__)
    logging.info('Цикл завершён: успешно %d, ошибок %d', success, errors)
    return errors


def main():
    cli = argparse.ArgumentParser(description='Периодическое обновление базы вузов')
    cli.add_argument('--hours', type=float, default=24)
    cli.add_argument('--timeout', type=int, default=1800)
    cli.add_argument('--once', action='store_true')
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='Без записи в БД')
    mode.add_argument('--write', dest='dry_run', action='store_false', help='Обновление БД (по умолчанию)')
    cli.set_defaults(dry_run=False)
    args = cli.parse_args()
    if not 0 < args.hours < float('inf') or args.timeout <= 0:
        cli.error('Интервал и таймаут должны быть положительными')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(message)s',
                        handlers=[logging.StreamHandler(), RotatingFileHandler(ROOT / 'monitor.log', maxBytes=2_000_000, backupCount=2, encoding='utf-8')])
    if not args.dry_run:
        from dotenv import load_dotenv
        load_dotenv(ROOT / '.env')
        if not os.getenv('DATABASE_URL'):
            cli.error('Укажите DATABASE_URL в .env')
        logging.info('Режим записи: все %d парсеров', len(PARSERS))
        logging.warning('ВлГУ использует локальные JSON/CSV: обновляйте их отдельно')
    try:
        while True:
            detail = ROOT / 'monitor_parsers.log'
            if detail.exists() and detail.stat().st_size > 10_000_000:
                detail.replace(ROOT / 'monitor_parsers.previous.log')
            errors = run_cycle(not args.dry_run, args.timeout)
            if args.once:
                return int(errors > 0)
            logging.info('Следующий цикл через %g ч после завершения', args.hours)
            time.sleep(args.hours * 3600)
    except KeyboardInterrupt:
        logging.info('Мониторинг остановлен')
        return 0


if __name__ == '__main__':
    sys.exit(main())
