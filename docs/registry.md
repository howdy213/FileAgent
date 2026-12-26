# 注册表操作细节

- 安装前会**先检测再安装**：逐个扩展名确认当前是否存在打开方式，以及打开方式是否已经指向 `FileAgent.exe`；任一项不满足时整体取消安装，不写任何注册表项。
- 安装时，优先读取 `HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\<ext>\UserChoice` 中的 `Progid`，若存在则修改该 ProgID 的 `shell\open\command`。
- 若无 UserChoice，则依次查找 `HKCU\Classes\<ext>`、`HKCR\<ext>`、以及 `OpenWithProgids` 中的 ProgID。
- 修改前会将当前命令备份到 `OriginalCommand` 值中，卸载时恢复。
- 若没有 ProgID，则直接修改 `HKCU\Classes\<ext>\shell\open\command`。
- `FileAgent.exe --ensure` 会静默重写上述所有已注册扩展名的命令为当前 `FileAgent.exe` 路径：已有 `OriginalCommand` 保留不覆盖，也不会把 `FileAgent.exe` 自身写进备份；没有任何打开方式的扩展名会被跳过。
- 所有修改仅限于 `HKEY_CURRENT_USER`，无需管理员权限（除非程序需要写入自身目录等）。
- 安装标记保存在 `HKCU\Software\FileAgent`，`FAConfig.exe --status` 通过 `FileAgent.exe` 查询该标记。

## 扩展名注册表编辑器

`tools/FAExtension.pyw` 是独立的扩展名注册表编辑器，只处理扩展名范围，不包含 FileAgent 的接管/备份逻辑，也不调用 `FileAgent.exe`：

- 扩展名列表来自 `HKCU\Software\Classes` 与 `HKCR` 中以点开头的项，支持筛选，也可手动添加尚未注册的扩展名。
- 选中扩展名后列出相关位置的所有值：`UserChoice`、`HKCU\Classes\<ext>`、`OpenWithProgids`、`shell\open\command`、生效 ProgID 的类项 / 命令 / `DefaultIcon`，以及它们在 `HKCR` 下的合并视图（只读）。
- 可直接编辑字符串、可扩展字符串与 DWORD 值，也可新增值、新建子键、删除值、删除键（含全部子项）；修改后会通知资源管理器刷新文件关联。
- 键路径可复制到剪贴板，便于在 regedit 中定位。
