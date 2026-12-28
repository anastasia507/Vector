"""Совместимость со старой командой запуска; мониторинг в monitor.py."""
from monitor import main

if __name__ == "__main__":
    raise SystemExit(main())
