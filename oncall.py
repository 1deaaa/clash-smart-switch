"""保留旧命令行入口，已有脚本可继续运行。"""
from clash_switch import main

if __name__ == "__main__":
    raise SystemExit(main())
