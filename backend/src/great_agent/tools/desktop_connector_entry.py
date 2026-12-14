"""PyInstaller entry point; absolute import also works when __package__ is empty."""
from great_agent.tools.desktop_connector import main

if __name__ == '__main__':
    raise SystemExit(main())
