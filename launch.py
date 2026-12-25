from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path


def _show_error(title: str, message: str) -> None:
    try:
        import tkinter as tk
        from tkinter import messagebox

        window = tk.Tk()
        window.withdraw()
        messagebox.showerror(title, message, parent=window)
        window.destroy()
    except Exception:
        pass


def main() -> int:
    project_dir = Path(__file__).resolve().parent
    os.chdir(project_dir)
    sys.path.insert(0, str(project_dir / "src"))
    log_dir = Path(os.getenv("LOCALAPPDATA", Path.home())) / "MyAIAgent" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "startup.log"
    try:
        from my_ai_agent.infrastructure.logging_setup import configure_logging
        configure_logging(log_dir)
        from my_ai_agent.ui.desktop import main as desktop_main
        return desktop_main()
    except Exception:
        details = traceback.format_exc()
        try:
            import logging
            logging.getLogger("my_ai_agent.startup").critical("Startup failed\n%s", details)
        except Exception:
            pass
        pending = project_dir / ".update_backups" / "pending.json"
        if pending.is_file():
            # An update was applied and has not yet proven it can start: undo it and try again once.
            try:
                from rollback import rollback_latest

                ok, message = rollback_latest(project_dir)
                details += f"\n\nAUTOMATIC ROLLBACK of the last update: {message}\n"
                if ok and not os.environ.get("MYAIAGENT_RELAUNCHED"):
                    import subprocess

                    subprocess.Popen([sys.executable, str(project_dir / "launch.py")], cwd=project_dir,
                                     env={**os.environ, "MYAIAGENT_RELAUNCHED": "1"})
            except Exception:
                details += "\nAutomatic rollback failed; run ROLLBACK_LAST_UPDATE.bat\n"
        try:
            log_file.write_text(details, encoding="utf-8")
        except OSError:
            pass
        _show_error(
            "My AI Agent - Startup error",
            "برنامه اجرا نشد. جزئیات خطا در این مسیر ذخیره شد:\n\n"
            f"{log_file}\n\n"
            "اگر خواستی، محتوای این فایل را برای پشتیبانی بفرست.",
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
