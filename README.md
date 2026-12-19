# Cloud Sync Indicator

在 GNOME 顶栏查看 iCloud Drive 和 OneDrive Personal 最近的双向同步结果，或手动发起同步。退出指示器后，用户级 systemd 定时器继续工作。界面每两秒读取本地状态，显示成功只代表上一次任务成功。

## 配置

需要 Linux、用户级 systemd、Bash、Python 3.11+、PyGObject、GTK 3、AyatanaAppIndicator3、GNOME AppIndicator 扩展和支持这两个云盘的 rclone（/usr/bin/rclone）。指示器优先从 UPower 读取电源状态。

在仓库根目录执行以下命令创建个人配置。已有配置会保留。

```bash
cp -n config.example.toml config.toml
```

编辑 config.toml 中的 icloud 和 onedrive 两节。local_directory 使用绝对路径或以 ~/ 开头的路径，remote 对应 rclone 中已配置的远端，rclone_options 数组的每一项是一个命令行参数。认证信息由 rclone 管理，个人配置不提交到 Git。

OneDrive 默认排除 Personal Vault，并启用访问检查。安装时仅在目标文件不存在时复制过滤规则到 ~/.config/rclone/onedrive-bisync.filter。

## 部署前确认

双向同步会传播删除。请先备份重要数据，确认两个本地目录和远端配对正确，已按 [rclone bisync 文档](https://rclone.org/bisync/) 完成首次同步并建立文件列表。OneDrive 两端需要满足 --check-access 的检查要求。安装脚本不会初始化同步或重新认证。

## 安装或更新

**执行下列命令会替换当前用户的同名服务，停用旧的 iCloud 挂载，并启动定时器和指示器。** 只做开发时请跳过。先等手动任务结束。

```bash
./install-service.sh
```

服务直接从当前仓库执行 Python 文件。移动仓库、修改本地目录或 units 模板后需要重新安装。修改其他同步参数后，下次任务会读取新配置。指示器在启动时读取配置。

定时和电源条件由 units 管理。接通外部电源时，iCloud 每 15 分钟触发，另设开机后两分钟触发。OneDrive 从每小时第 2 分钟起每 5 分钟触发。手动任务允许使用电池。

## 开发

- cloud_sync_config.py 读取 TOML、校验字段并构造 rclone 命令。
- cloud_sync_runner.py 为每个云盘单独加锁，检查挂载点，运行同步并记录结果。
- cloud_sync_state.py 提供状态文件路径和读取方法。默认状态目录为 ~/.local/state/cloud-sync-indicator，详细日志位于 ~/.local/state/rclone。
- cloud_sync_indicator.py 显示状态并请求 systemd 启动手动任务。

测试使用示例配置、临时文件和模拟的命令返回值，无需登录云盘。

```bash
python3 -m unittest discover -s tests -v
```
