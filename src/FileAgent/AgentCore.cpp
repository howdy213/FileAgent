/*
 * Copyright 2026 howdy213
 *
 * This file is part of FileAgent.
 *
 * FileAgent is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * FileAgent is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with FileAgent. If not, see <https://www.gnu.org/licenses/>.
 *
 * 实现安装、卸载、代理打开及路径辅助函数
 */
#include "FileAgent.h"
#include "WinUtils/WinUtils.h"
#include <ShlObj.h>
#include <chrono>
#include <ctime>
#include <format>
#include <WinUtils/WinReg.h>
using namespace std;
using namespace WinUtils;
namespace fs = filesystem;

// ==================== 路径辅助 ====================
wstring MakeBackupPath(const wstring& sourceFile) {
    fs::path src(sourceFile);
    wstring backupName;
    if (g_addTimestamp) {
        auto now = chrono::system_clock::now();
        auto time = chrono::system_clock::to_time_t(now);
        tm tm;
        localtime_s(&tm, &time);
        wstring timestamp = format(L"{:04d}{:02d}{:02d}_{:02d}{:02d}{:02d}",
            tm.tm_year + 1900, tm.tm_mon + 1, tm.tm_mday,
            tm.tm_hour, tm.tm_min, tm.tm_sec);
        backupName = format(L"{}_{}{}", src.stem().wstring(), timestamp, src.extension().wstring());
    }
    else {
        backupName = src.filename().wstring();
    }
    return (fs::path(g_backupStorePath) / backupName).wstring();
}

void EnsureBackupDir() {
    fs::path dir = g_backupStorePath;
    if (!fs::exists(dir)) fs::create_directories(dir);
}

// ==================== 备份通知 ====================
// 启动 EnaPath 指向的程序并传入 -toast "消息"，不等待其退出
static void ShowBackupToast(const wstring& message) {
    if (g_enaPath.empty()) return;

    const wstring commandLine = L"\"" + g_enaPath + L"\" -toast \"" + message + L"\"";
    vector<WCHAR> buffer(commandLine.begin(), commandLine.end());
    buffer.push_back(L'\0');

    STARTUPINFOW si = { sizeof(si) };
    PROCESS_INFORMATION pi = {};
    if (CreateProcessW(nullptr, buffer.data(), nullptr, nullptr, FALSE,
        0, nullptr, fs::path(g_enaPath).parent_path().c_str(), &si, &pi)) {
        CloseHandle(pi.hThread);
        CloseHandle(pi.hProcess);
    }
    else {
        logger.DLog(LogLevel::Warn, L"启动通知程序失败: " + g_enaPath);
    }
}

// ==================== 安装状态 ====================
bool IsInstalled() {
    return ReadRegString(HKEY_CURRENT_USER, REG_KEY_PATH, REG_INSTALLED_VALUE) == L"1";
}

bool SetInstalledFlag() {
    return WriteRegString(HKEY_CURRENT_USER, REG_KEY_PATH, REG_INSTALLED_VALUE, L"1");
}

void RemoveInstalledFlag() {
    try {
        RegKey key;
        key.Open(HKEY_CURRENT_USER, REG_KEY_PATH, KEY_WRITE);
        key.DeleteValue(REG_INSTALLED_VALUE);
    }
    catch (...) { /* ignore */ }
}

// ==================== 打开方式检测 ====================
// 从打开命令中取出可执行文件名（命令的第一个参数）
static wstring ExtractExeNameFromCommand(const wstring& command) {
    wstring text = command;
    const size_t first = text.find_first_not_of(L" \t");
    if (first == wstring::npos) return L"";
    text.erase(0, first);

    wstring token;
    if (text.front() == L'\"') {
        const size_t end = text.find(L'\"', 1);
        token = (end == wstring::npos) ? text.substr(1) : text.substr(1, end - 1);
    }
    else {
        const size_t end = text.find_first_of(L" \t");
        token = (end == wstring::npos) ? text : text.substr(0, end);
    }

    const size_t sep = token.find_last_of(L"\\/");
    if (sep != wstring::npos) token = token.substr(sep + 1);
    return token;
}

// 打开命令是否已经指向 FileAgent.exe
static bool IsFileAgentCommand(const wstring& command) {
    return _wcsicmp(ExtractExeNameFromCommand(command).c_str(), (APP_NAME + L".exe").c_str()) == 0;
}

// 扩展名当前的打开方式信息（与安装逻辑一致：优先 ProgID，其次扩展名本身）
struct OpenCommandInfo {
    wstring progId;          // 空表示没有 ProgID
    wstring hkcuCommandKey;  // HKCU 下的命令键（相对路径）
    wstring hkcrCommandKey;  // HKCR 下的命令键（相对路径）
    wstring currentCommand;  // 当前实际生效的打开命令
};

static OpenCommandInfo ResolveOpenCommand(const wstring& ext) {
    OpenCommandInfo info;
    info.progId = GetProgID(ext);

    if (!info.progId.empty()) {
        info.hkcuCommandKey = L"Software\\Classes\\" + info.progId + L"\\shell\\open\\command";
        info.hkcrCommandKey = info.progId + L"\\shell\\open\\command";
    }
    else {
        info.hkcuCommandKey = L"Software\\Classes\\" + ext + L"\\shell\\open\\command";
        info.hkcrCommandKey = ext + L"\\shell\\open\\command";
    }

    info.currentCommand = ReadRegString(HKEY_CURRENT_USER, info.hkcuCommandKey, L"");
    if (info.currentCommand.empty()) {
        info.currentCommand = ReadRegString(HKEY_CLASSES_ROOT, info.hkcrCommandKey, L"");
    }
    return info;
}

// ==================== 安装 ====================
bool Install() {
    if (IsInstalled()) {
        MessageBoxW(nullptr, L"FileAgent 已经安装，无需重复操作。若程序位置有变化，请执行 FileAgent.exe --ensure 重新注册。",
            L"提示", MB_OK | MB_ICONINFORMATION);
        return true;
    }

    // ---- 先检测再安装：任意一个扩展名不满足条件时，全部安装都不执行 ----
    vector<wstring> blocked;
    for (const auto& ext : g_extensions) {
        const OpenCommandInfo info = ResolveOpenCommand(ext);
        if (info.currentCommand.empty()) {
            blocked.push_back(ext + L"：没有已存在的打开方式");
        }
        else if (IsFileAgentCommand(info.currentCommand)) {
            blocked.push_back(ext + L"：打开方式已经是 " + APP_NAME + L".exe");
        }
    }
    if (!blocked.empty()) {
        wstring detail;
        for (const auto& line : blocked) detail += L"\n  " + line;
        logger.Log(LogLevel::Warn, L"安装已取消，以下扩展名不满足安装条件:" + detail);
        MessageBoxW(nullptr,
            (L"安装已取消，未对注册表做任何修改。\n以下扩展名不满足安装条件：" + detail +
                L"\n\n安装需要已存在的第三方打开方式，以便备份后接管；\n若只是刷新已注册的打开方式，请执行 FileAgent.exe --ensure。").c_str(),
            L"安装", MB_OK | MB_ICONWARNING);
        return false;
    }

    wstring myPath = GetCurrentProcessPath();
    wstring myCommand = L"\"" + myPath + L"\" \"%1\"";

    for (const auto& ext : g_extensions) {
        wstring progId = GetProgID(ext);   // 优先从 UserChoice 读取

        if (!progId.empty()) {
            // ---- 有 ProgID：修改该 ProgID 的 command ----
            wstring userProgKey = L"Software\\Classes\\" + progId;
            wstring userCommandKey = userProgKey + L"\\shell\\open\\command";
            wstring userIconKey = userProgKey + L"\\DefaultIcon";

            // 确保 HKCU 中存在命令和图标键（若没有则从 HKCR 复制）
            HKEY hTest;
            if (RegOpenKeyExW(HKEY_CURRENT_USER, userCommandKey.c_str(), 0, KEY_READ, &hTest) != ERROR_SUCCESS) {
                CopyRegistryKey(HKEY_CLASSES_ROOT, progId + L"\\shell\\open\\command",
                    HKEY_CURRENT_USER, userCommandKey);
            }
            else {
                RegCloseKey(hTest);
            }
            if (RegOpenKeyExW(HKEY_CURRENT_USER, userIconKey.c_str(), 0, KEY_READ, &hTest) != ERROR_SUCCESS) {
                CopyRegistryKey(HKEY_CLASSES_ROOT, progId + L"\\DefaultIcon",
                    HKEY_CURRENT_USER, userIconKey);
            }
            else {
                RegCloseKey(hTest);
            }

            // 备份原始命令
            if (ReadRegString(HKEY_CURRENT_USER, userCommandKey, L"OriginalCommand").empty()) {
                wstring current = ReadRegString(HKEY_CURRENT_USER, userCommandKey, L"");
                WriteRegString(HKEY_CURRENT_USER, userCommandKey, L"OriginalCommand", current);
            }

            // 写入新命令
            if (!WriteRegString(HKEY_CURRENT_USER, userCommandKey, L"", myCommand)) {
                logger.Log(LogLevel::Error, format(L"安装失败：无法写入命令键 {}", userCommandKey));
                return false;
            }
            logger.Log(LogLevel::Info, format(L"已为扩展 {} 通过 ProgID {} 设置命令", ext, progId));

            // 存储实际使用的 ProgID，用于卸载时恢复
            wstring storedProgidKey = L"InstalledProgid_" + ext.substr(1);
            WriteRegString(HKEY_CURRENT_USER, REG_KEY_PATH, storedProgidKey, progId);
        }
        else {
            // ---- 无 ProgID：仅修改 HKCU\Classes\<ext>\shell\open\command ----
            wstring userCommandKey = L"Software\\Classes\\" + ext + L"\\shell\\open\\command";

            wstring original = ReadRegString(HKEY_CURRENT_USER, userCommandKey, L"");
            if (original.empty()) {
                original = ReadRegString(HKEY_CLASSES_ROOT, userCommandKey, L"");
            }
            if (!original.empty()) {
                WriteRegString(HKEY_CURRENT_USER, userCommandKey, L"OriginalCommand", original);
            }
            else {
                WriteRegString(HKEY_CURRENT_USER, userCommandKey, L"OriginalCommand", L"");
            }

            if (!WriteRegString(HKEY_CURRENT_USER, userCommandKey, L"", myCommand)) {
                logger.Log(LogLevel::Error, format(L"安装失败：无法为扩展 {} 写入命令", ext));
                return false;
            }
            logger.Log(LogLevel::Info, format(L"已为扩展 {} 直接设置命令（无 ProgID）", ext));
        }
    }

    SetInstalledFlag();
    SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST, nullptr, nullptr);
    logger.Log(LogLevel::Info, L"安装成功");

    MessageBoxW(nullptr, (L"FileAgent 安装成功。\n双击文档时会自动备份到 " + g_backupStorePath + L"。").c_str(),
        L"安装", MB_OK | MB_ICONINFORMATION);
    return true;
}

// ==================== 卸载 ====================
bool Uninstall() {
    if (!IsInstalled()) {
        MessageBoxW(nullptr, L"FileAgent 尚未安装。", L"提示", MB_OK | MB_ICONINFORMATION);
        return false;
    }

    for (const auto& ext : g_extensions) {
        // 优先读取安装时存储的 ProgID
        wstring storedProgidKey = L"InstalledProgid_" + ext.substr(1);
        wstring progId = ReadRegString(HKEY_CURRENT_USER, REG_KEY_PATH, storedProgidKey);
        if (progId.empty()) {
            // 兼容旧版本（未存储的情况）或用户手动删除存储值
            progId = GetProgID(ext);
        }

        if (!progId.empty()) {
            wstring userCommandKey = L"Software\\Classes\\" + progId + L"\\shell\\open\\command";
            wstring original = ReadRegString(HKEY_CURRENT_USER, userCommandKey, L"OriginalCommand");
            if (!original.empty()) {
                WriteRegString(HKEY_CURRENT_USER, userCommandKey, L"", original);
                try {
                    RegKey key;
                    key.Open(HKEY_CURRENT_USER, userCommandKey, KEY_SET_VALUE);
                    key.DeleteValue(L"OriginalCommand");
                }
                catch (...) {}
            }
            logger.Log(LogLevel::Info, format(L"已恢复 ProgID {} 的原始命令", progId));

            // 删除存储的 ProgID 值
            try {
                RegKey key;
                key.Open(HKEY_CURRENT_USER, REG_KEY_PATH, KEY_WRITE);
                key.DeleteValue(storedProgidKey);
            }
            catch (...) {}
        }
        else {
            // 无 ProgID：恢复扩展本身的命令
            wstring userCommandKey = L"Software\\Classes\\" + ext + L"\\shell\\open\\command";
            wstring original = ReadRegString(HKEY_CURRENT_USER, userCommandKey, L"OriginalCommand");
            if (!original.empty()) {
                if (original == L"") {
                    // 原始为空，则删除 open 键
                    try {
                        RegKey key;
                        key.Open(HKEY_CURRENT_USER, L"Software\\Classes\\" + ext + L"\\shell", KEY_WRITE);
                        key.DeleteKey(L"open", 0);
                    }
                    catch (...) {}
                }
                else {
                    WriteRegString(HKEY_CURRENT_USER, userCommandKey, L"", original);
                    try {
                        RegKey key;
                        key.Open(HKEY_CURRENT_USER, userCommandKey, KEY_SET_VALUE);
                        key.DeleteValue(L"OriginalCommand");
                    }
                    catch (...) {}
                }
                logger.Log(LogLevel::Info, format(L"已恢复扩展 {} 的原始命令", ext));
            }
        }
    }

    RemoveInstalledFlag();
    SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST, nullptr, nullptr);
    logger.Log(LogLevel::Info, L"卸载成功");
    MessageBoxW(nullptr, L"FileAgent 已卸载，文件关联已恢复。", L"卸载", MB_OK | MB_ICONINFORMATION);
    return true;
}

// ==================== 静默重新注册 ====================
// --ensure：不弹任何窗口，为所有扩展名重新写入当前 FileAgent.exe 的打开命令
bool Ensure() {
    const wstring myCommand = L"\"" + GetCurrentProcessPath() + L"\" \"%1\"";
    bool ok = true;

    for (const auto& ext : g_extensions) {
        const OpenCommandInfo info = ResolveOpenCommand(ext);

        // 既没有打开方式、也没有可用的原始命令备份时，注册后无法打开文件，跳过该扩展名
        const bool hasBackup =
            !ReadRegString(HKEY_CURRENT_USER, info.hkcuCommandKey, L"OriginalCommand").empty();
        if (info.currentCommand.empty() && !hasBackup) {
            logger.Log(LogLevel::Warn, format(L"重新注册跳过 {}：没有已存在的打开方式", ext));
            continue;
        }

        if (!info.progId.empty()) {
            // 确保 HKCU 中存在命令与图标键（缺失时从 HKCR 复制）
            HKEY hTest = nullptr;
            if (RegOpenKeyExW(HKEY_CURRENT_USER, info.hkcuCommandKey.c_str(), 0, KEY_READ, &hTest) != ERROR_SUCCESS) {
                CopyRegistryKey(HKEY_CLASSES_ROOT, info.progId + L"\\shell\\open\\command",
                    HKEY_CURRENT_USER, info.hkcuCommandKey);
            }
            else {
                RegCloseKey(hTest);
            }
            const wstring userIconKey = L"Software\\Classes\\" + info.progId + L"\\DefaultIcon";
            if (RegOpenKeyExW(HKEY_CURRENT_USER, userIconKey.c_str(), 0, KEY_READ, &hTest) != ERROR_SUCCESS) {
                CopyRegistryKey(HKEY_CLASSES_ROOT, info.progId + L"\\DefaultIcon",
                    HKEY_CURRENT_USER, userIconKey);
            }
            else {
                RegCloseKey(hTest);
            }

            // 备份原始命令：已有备份时保留，且绝不把 FileAgent 自己的命令当作原始命令
            if (ReadRegString(HKEY_CURRENT_USER, info.hkcuCommandKey, L"OriginalCommand").empty()) {
                wstring current = ReadRegString(HKEY_CURRENT_USER, info.hkcuCommandKey, L"");
                if (current.empty()) current = info.currentCommand;
                if (!IsFileAgentCommand(current)) {
                    WriteRegString(HKEY_CURRENT_USER, info.hkcuCommandKey, L"OriginalCommand", current);
                }
            }

            if (!WriteRegString(HKEY_CURRENT_USER, info.hkcuCommandKey, L"", myCommand)) {
                logger.Log(LogLevel::Error, format(L"重新注册失败：无法写入命令键 {}", info.hkcuCommandKey));
                ok = false;
                continue;
            }
            WriteRegString(HKEY_CURRENT_USER, REG_KEY_PATH, L"InstalledProgid_" + ext.substr(1), info.progId);
        }
        else {
            if (ReadRegString(HKEY_CURRENT_USER, info.hkcuCommandKey, L"OriginalCommand").empty()
                && !IsFileAgentCommand(info.currentCommand)) {
                WriteRegString(HKEY_CURRENT_USER, info.hkcuCommandKey, L"OriginalCommand", info.currentCommand);
            }
            if (!WriteRegString(HKEY_CURRENT_USER, info.hkcuCommandKey, L"", myCommand)) {
                logger.Log(LogLevel::Error, format(L"重新注册失败：无法为扩展 {} 写入命令", ext));
                ok = false;
                continue;
            }
        }
        logger.Log(LogLevel::Info, format(L"已重新注册扩展 {}", ext));
    }

    if (ok) {
        SetInstalledFlag();
        SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST, nullptr, nullptr);
        logger.Log(LogLevel::Info, L"重新注册完成");
    }
    return ok;
}

static bool IsPathUnderAnyRoot(const fs::path& path, const vector<wstring>& roots) {
    for (const auto& root : roots) {
        if (root.empty()) continue;
        if (path.wstring().find(root) == 0) {
            return true;
        }
    }
    return false;
}

// ==================== 代理打开 ====================
void AgentOpen(const wstring& filePath) {
    if (!fs::exists(filePath)) {
        MessageBoxW(nullptr, L"文件不存在或无法访问。", L"错误", MB_ICONERROR);
        return;
    }

    // ---- 跳过备份判断 ----
    bool shouldSkipBackup = false;
    if (!g_skipBackupRoots.empty() && IsPathUnderAnyRoot(filePath, g_skipBackupRoots)) {
        shouldSkipBackup = true;
    }
    if (!shouldSkipBackup && !g_backupStorePath.empty() && IsPathUnderAnyRoot(filePath, { g_backupStorePath })) {
        shouldSkipBackup = true;
        logger.DLog(LogLevel::Info, L"文件位于备份存储目录，跳过备份: " + filePath);
    }

    wstring targetFile = filePath; // 默认打开原件

    if (shouldSkipBackup) {
        logger.DLog(LogLevel::Info, L"跳过备份，直接打开原件: " + filePath);
    }
    else {
        // 执行备份
        EnsureBackupDir();
        wstring backupPath = MakeBackupPath(filePath);

        bool backupExists = fs::exists(backupPath);
        bool performBackup = true;

        // 备份已存在且大小、修改时间与源文件一致时，视为源文件未更新，不弹通知
        bool updated = true;
        if (backupExists) {
            std::error_code srcSizeErr, bakSizeErr, srcTimeErr, bakTimeErr;
            const auto srcSize = fs::file_size(filePath, srcSizeErr);
            const auto bakSize = fs::file_size(backupPath, bakSizeErr);
            const auto srcTime = fs::last_write_time(filePath, srcTimeErr);
            const auto bakTime = fs::last_write_time(backupPath, bakTimeErr);
            if (!srcSizeErr && !bakSizeErr && !srcTimeErr && !bakTimeErr &&
                srcSize == bakSize && srcTime == bakTime) {
                updated = false;
            }
        }

        if (backupExists && !g_overwrite) {
            logger.DLog(LogLevel::Info, L"备份文件已存在且 Overwrite=false，跳过备份: " + backupPath);
            performBackup = false;
        }

        if (performBackup) {
            // FALSE 表示覆盖已有文件（CopyFile 的 bFailIfExists 参数）
            bool backupOk = CopyFileW(filePath.c_str(), backupPath.c_str(), FALSE);
            if (!backupOk) {
                logger.DLog(LogLevel::Warn, L"备份文件失败，将继续尝试打开原件");
                // backupOk 失败时 targetFile 保持为原件（默认）
            }
            else {
                logger.DLog(LogLevel::Info, L"备份成功: " + backupPath);
                if (updated) {
                    // 通知中只显示最后一级文件夹与文件名，避免完整路径过长
                    const fs::path backupFsPath(backupPath);
                    wstring displayName = backupFsPath.filename().wstring();
                    const wstring parentName = backupFsPath.parent_path().filename().wstring();
                    if (!parentName.empty()) displayName = parentName + L"\\" + displayName;
                    ShowBackupToast(L"已备份到: " + displayName);
                }
                if (g_openCopy) {
                    targetFile = backupPath;
                    logger.DLog(LogLevel::Info, L"配置为打开副本: " + targetFile);
                }
            }
        }
        else {
            // 跳过备份：targetFile 保持为原件
            if (g_openCopy) {
                logger.DLog(LogLevel::Warn, L"由于 Overwrite=false 且备份文件已存在，无法打开副本，将打开原件");
            }
        }
    }

    // ---- 获取原始打开命令 ----
    fs::path p(filePath);
    wstring ext = p.extension().wstring();
    for (auto& c : ext) c = towlower(c);

    wstring progId = GetProgID(ext);
    wstring originalCommand;
    if (!progId.empty()) {
        wstring userCommandKey = L"Software\\Classes\\" + progId + L"\\shell\\open\\command";
        originalCommand = ReadRegString(HKEY_CURRENT_USER, userCommandKey, L"OriginalCommand");
        if (originalCommand.empty()) {
            originalCommand = ReadRegString(HKEY_CLASSES_ROOT, progId + L"\\shell\\open\\command", L"");
        }
    }
    else {
        wstring userCommandKey = L"Software\\Classes\\" + ext + L"\\shell\\open\\command";
        originalCommand = ReadRegString(HKEY_CURRENT_USER, userCommandKey, L"OriginalCommand");
        if (originalCommand.empty()) {
            originalCommand = ReadRegString(HKEY_CLASSES_ROOT, userCommandKey, L"");
        }
    }

    if (originalCommand.empty()) {
        logger.DLog(LogLevel::Error, L"无法找到原始打开程序");
        MessageBoxW(nullptr, L"无法找到该文件类型的关联程序，请检查注册表。", L"错误", MB_ICONERROR);
        return;
    }

    // ---- 替换 %1 并启动 ----
    wstring command = originalCommand;
    wstring targetWithQuotes = L"\"" + targetFile + L"\"";

    size_t pos = command.find(L"\"%1\"");
    if (pos != wstring::npos) {
        command.replace(pos, 4, targetWithQuotes);
    }
    else {
        pos = command.find(L"%1");
        if (pos != wstring::npos) {
            command.replace(pos, 2, targetWithQuotes);
        }
        else {
            command += L" " + targetWithQuotes;
        }
    }

    STARTUPINFOW si = { sizeof(si) };
    PROCESS_INFORMATION pi = { 0 };
    si.dwFlags = STARTF_USESHOWWINDOW;
    si.wShowWindow = SW_SHOWNORMAL;

    vector<WCHAR> cmdLine(command.begin(), command.end());
    cmdLine.push_back(0);

    if (!CreateProcessW(nullptr, cmdLine.data(), nullptr, nullptr, FALSE,
        CREATE_DEFAULT_ERROR_MODE, nullptr, nullptr, &si, &pi)) {
        DWORD err = GetLastError();
        wstring errMsg = format(L"启动原始程序失败，错误码: {}", err);
        MessageBoxW(nullptr, errMsg.c_str(), L"错误", MB_ICONERROR);
        logger.DLog(LogLevel::Error, errMsg);
        return;
    }
    CloseHandle(pi.hProcess);
    CloseHandle(pi.hThread);
}