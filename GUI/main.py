"""Launch local GUI; --classic retains the earlier Tkinter interface."""
import argparse
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main():
    parser = argparse.ArgumentParser(description='TEA LAB 自助点单')
    parser.add_argument('--classic', action='store_true', help='使用旧版 Tkinter 界面')
    parser.add_argument('--demo', action='store_true', help='旧版独立模拟模式')
    parser.add_argument('--demo-failure', action='store_true', help='旧版失败演示')
    parser.add_argument('--no-browser', action='store_true', help='只启动本地服务，输出访问地址')
    args = parser.parse_args()
    if args.classic or args.demo or args.demo_failure:
        from GUI.classic import main as old_main
        sys.argv = [sys.argv[0]] + (['--demo-failure'] if args.demo_failure else ['--demo'] if args.demo else [])
        old_main()
    else:
        from GUI.local_app import run
        run(open_browser=not args.no_browser)

if __name__ == '__main__':
    main()
