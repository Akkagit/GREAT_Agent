"""Run interactively from the trusted service host, never through web or desktop IPC."""
import argparse
import getpass
from pathlib import Path
import sys
import warnings

from fastapi import HTTPException

from great_agent.account_invitations import rotate_admin
from great_agent.web_auth import AuthStore


def main():
    parser = argparse.ArgumentParser(description="在服务主机本地更换 GREAT 管理员密码")
    parser.add_argument("--instance", choices=("production", "trial"), required=True)
    options = parser.parse_args()
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise SystemExit("需要独立的交互式终端，禁止通过管道传入密码。")
    root = Path(__file__).resolve().parents[1]
    directory = "data" if options.instance == "production" else "data/trial"
    path = root / directory / "web_auth.db"
    print(f"目标认证库 {path}。保存后管理员的桌面端和网页会话均会失效。")
    username = input("请输入目标管理员用户名，直接回车取消 > ").strip()
    if not username:
        return
    warnings.simplefilter("error", getpass.GetPassWarning)
    try:
        store = AuthStore(root, database_path=path)
        with store.connect() as db:
            admin = db.execute("SELECT id FROM account WHERE role='admin' AND enabled=1 AND username=?",
                               (username,)).fetchone()
        if not admin:
            raise SystemExit("目标管理员不存在或已停用。")
        print(f"将更换 {options.instance} 实例中管理员 {username}（ID {admin['id']}）的密码。")
        current = getpass.getpass("管理员当前密码 > ")
        new = getpass.getpass("新密码（12–128 位） > ")
        if new != getpass.getpass("再次输入新密码 > "):
            raise SystemExit("两次输入不一致，已取消。")
        rotate_admin(store, username, current, new, expected_id=admin["id"])
    except (getpass.GetPassWarning, EOFError, KeyboardInterrupt):
        raise SystemExit("输入已中断，未确认变更。") from None
    except HTTPException as error:
        raise SystemExit(error.detail) from None
    print("管理员密码已更新，旧会话已撤销。")


if __name__ == "__main__":
    main()
