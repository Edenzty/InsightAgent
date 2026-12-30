"""Local operator commands. Real keys are shown once in the operator's terminal."""

import os
from tempfile import TemporaryDirectory

from .directory import Directory
from .store import Problem


def register(commands):
    parser = commands.add_parser("team", help="管理本机团队模式")
    parser.add_argument(
        "--root", default="data/team", help="团队目录，仅供本机管理员访问"
    )
    actions = parser.add_subparsers(dest="action", required=True)
    grant = actions.add_parser("grant", help="发放个人登录密钥")
    grant.add_argument("username")
    grant.add_argument("department")
    grant.add_argument("--role", choices=("reader", "editor"), default="reader")
    grant.add_argument(
        "--replace",
        action="store_true",
        help="使旧密钥和登录失效。转岗或重新启用后使用新的个人空间",
    )
    actions.add_parser("revoke", help="停用账号并撤销全部会话").add_argument("username")
    actions.add_parser("list", help="列出本机团队账号")
    for name, description in [
        ("serve", "启动已有团队"),
        ("demo", "启动临时团队，退出时清理"),
    ]:
        start = actions.add_parser(name, help=description)
        start.add_argument("--port", type=int, default=8783)
        start.add_argument("--model-directory")


def serve(directory, args):
    # This command runs in its own process. Never inherit opt-in tracing from a dev shell.
    for variable in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "LANGCHAIN_TRACING"):
        os.environ[variable] = "false"
    os.environ["HF_HUB_OFFLINE"] = "1"
    import uvicorn
    from .app import create_app

    app = create_app(team_root=directory.root, model_directory=args.model_directory)
    print(f"团队工作台 http://127.0.0.1:{args.port}/", flush=True)
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=args.port,
        access_log=False,
        proxy_headers=False,
        log_level="warning",
    )


def issue(directory, username, department, role, replace=False):
    key = directory.grant(username, department, role, replace=replace)
    print(f"{username}  {department}  {role}  {key}", flush=True)


def run(args):
    directory = Directory(args.root)
    try:
        if args.action == "demo":
            with TemporaryDirectory(prefix="insight-team-") as temp:
                demo = Directory(temp)
                print("临时团队 · 关闭本次服务后不保留数据。仅用于本机演练。")
                print("复制每行最后一项登录。请不要分享或截图这些密钥。")
                for account in [
                    ("lin", "support", "editor"),
                    ("mei", "support", "reader"),
                    ("chen", "hr", "editor"),
                ]:
                    issue(demo, *account)
                serve(demo, args)
        elif args.action == "serve":
            serve(directory, args)
        elif args.action == "grant":
            print("下方密钥仅显示一次，请私下保管。")
            issue(directory, args.username, args.department, args.role, args.replace)
        elif args.action == "revoke":
            directory.revoke(args.username)
            print("已停用", args.username)
        else:
            for r in directory.accounts():
                print(
                    r["username"],
                    r["department"],
                    r["role"],
                    "启用" if r["enabled"] else "已停用",
                )
    except Problem as exc:
        messages = {
            "directory_unavailable": "找不到可用的团队账号库。请检查 --root 或先用 grant 建立账号。",
            "account_exists": "账号已存在。只有明确换钥、转岗或重新授权时才添加 --replace。",
            "account_not_found": "找不到这个账号。",
            "invalid_team_name": "账号和部门名须以小写英文字母开头，最多 32 字符，只用小写字母、数字、下划线或减号。",
        }
        raise SystemExit(messages.get(exc.code, exc.code)) from None
