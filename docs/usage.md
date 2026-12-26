# 安装与卸载

## 安装

以管理员权限（或当前用户）运行：

```cmd
FileAgent.exe install
```

程序将：

1. 读取配置（`FileAgent.ini`），若不存在则创建默认配置。
2. 先检测 `Extensions` 中每个扩展名当前的实际打开方式：
   - 若某个扩展名**没有已存在的打开方式**，或**打开方式已经是 `FileAgent.exe`**，则判定不满足安装条件；
   - 只要任意一个扩展名不满足条件，**整个安装都不会执行**，不会修改任何注册表项（避免覆盖已有备份或把自身当成原始命令）。
3. 为 `Extensions` 列表中每个扩展名修改当前用户的文件关联，指向 `FileAgent.exe`。
4. 在注册表 `HKCU\Software\FileAgent` 中标记已安装，并存储原始命令。

## 重新注册（静默）

```cmd
FileAgent.exe ensure
FileAgent.exe --ensure
```

- **不弹出任何窗口**，直接把所有扩展名的打开方式重写为当前 `FileAgent.exe` 的路径。
- 适用于程序移动位置后关联失效的情况：已有 `OriginalCommand` 备份会原样保留，不会用 `FileAgent.exe` 覆盖备份。
- 既没有 ProgID 也没有任何打开方式的扩展名会被跳过（无从备份原始命令）。
- 与 `install` 不同，`ensure` 不要求“打开方式尚不是 FileAgent”，因此可在已注册状态下反复执行。

## 卸载

```cmd
FileAgent.exe uninstall
```

程序将：

1. 恢复所有被修改的扩展名的原始打开命令（若备份了原始命令）。
2. 删除注册表中的安装标记和存储的 ProgID。

## 无命令参数

直接运行 `FileAgent.exe "文件路径"`（或双击已关联的文件）会执行备份并打开文件。
