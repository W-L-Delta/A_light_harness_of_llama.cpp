# legacy/ —— 历史 / 排障脚本（不受支持）

这里的 24 个编号脚本是开发期按**作者自己的机器**写的：写死了 `~/WinD` 挂载点、
`~/llama-ui` 安装目录和当时的模型名。它们完成了当时的排障任务，留在仓库里是
为了可追溯，**不是给用户跑的**。

## 普通用户不需要它们

安装与日常使用只走这四个入口：

```
scripts/setup-linux.sh      # 一键安装（检测显卡 → 下载 llama.cpp → systemd）
scripts/install-linux.sh    # 安装到已有目录
scripts/open-panel.sh       # 打开面板（浏览器）
scripts/start-llama.sh      # 启动 llama-server
```

自检与同步走 `scripts/linux/run.sh 06-check-server.sh` / `26-update-ui.sh`。

## 如果确实要用其中一个

⚠️ **移动过目录，路径推导要自己看一眼**。这些脚本开头通常是：

```bash
HERE="$(cd "$(dirname "$0")" && pwd)"
SHARE="$(cd "$HERE/../../.." && pwd)"     # 原来是共享盘根目录
```

它们原先位于 `<repo>/scripts/linux/`，`../../..` 正好落在共享盘根
（`.../WinD`）。现在位于 `<repo>/scripts/linux/legacy/`，多了一层，
同样的 `../../..` 会落到 `<repo>/scripts`，报告就写错地方了。

要用的话，把那一行改成 `"$HERE/../../../.."`，或者直接传绝对路径。

## 分组（原编号含义）

| 编号 | 大致作用 |
|---|---|
| 01–03 | 显卡/驱动/加速器诊断与修复（只读或需 sudo） |
| 04–09 | 安装 llama.cpp、冒烟、启动、装界面、systemd |
| 10–19 | GTK 外壳与界面补丁的一串迭代（已被 `shell/llama_chat.py` 取代） |
| 20–25 | systemd 控制、视觉附件、图片相关的排障 |

它们之间还有互相调用（如 `07` `08` `09` 调 `04`），所以整体一起移过来，
同目录内的相对调用仍然有效。

## 为什么不再维护

- Windows/Linux 两套启动器与安装布局已经分叉，维护成本翻倍；
  新的改动统一进 `setup-linux.sh` / `install-linux.sh` 这条线
- 这些脚本里的路径、模型名、服务名都是当时那台机器的快照，
  对别人没有复制价值
- 结论：**留着当史料，不当工具**
