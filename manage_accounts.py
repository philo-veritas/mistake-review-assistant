#!/usr/bin/env python3
"""Manage local accounts without putting passwords in shell history."""
from __future__ import annotations

import argparse
import getpass

import auth


def main() -> int:
    parser = argparse.ArgumentParser(description="管理错题分层作业账号")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create")
    create.add_argument("username")
    create.add_argument("--type", choices=("teacher", "student", "admin"), required=True, dest="account_type")
    for name in ("reset-password", "disable", "enable"):
        command = sub.add_parser(name); command.add_argument("username")
    sub.add_parser("list")
    orphan = sub.add_parser("assign-orphans", help="将认证上线前的无主数据归属到指定账号")
    orphan.add_argument("username")
    args = parser.parse_args()
    try:
        if args.command == "list":
            for account in auth.list_accounts():
                status = "disabled" if account["disabled"] else "active"
                print(f"{account['username']}\t{account['account_type']}\t{status}")
        elif args.command == "assign-orphans":
            print(f"已归属 {auth.assign_orphaned_data(args.username)} 条历史记录。")
        elif args.command == "create":
            password = getpass.getpass("密码（至少 8 位）：")
            confirm = getpass.getpass("再次输入密码：")
            if password != confirm:
                raise ValueError("两次输入的密码不一致。")
            account = auth.create_account(args.username, password, args.account_type)
            print(f"已创建 {account['username']} ({account['account_type']})")
        elif args.command == "reset-password":
            password = getpass.getpass("新密码（至少 8 位）：")
            confirm = getpass.getpass("再次输入新密码：")
            if password != confirm:
                raise ValueError("两次输入的密码不一致。")
            auth.reset_password(args.username, password); print("密码已重置，已有会话已失效。")
        else:
            auth.disable_account(args.username, args.command == "disable")
            print("账号已禁用，已有会话已失效。" if args.command == "disable" else "账号已启用。")
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
