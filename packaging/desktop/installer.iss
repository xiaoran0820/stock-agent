; QPan金融终端的 Windows 安装程序（Inno Setup 6）。在项目根目录先用 PyInstaller 打出 dist\QPan-Terminal\，再运行：
;   iscc packaging\desktop\installer.iss
; 生成 dist\QPan-Terminal-<版本>-windows-setup.exe。GitHub Actions 里的步骤见 .github/workflows/build.yml。
; 默认装到当前用户的目录（%LOCALAPPDATA%\Programs\QPan-Terminal），不需要管理员权限。
; 2026-12-19 以前叫「看盘助手」（程序文件 Kanpan.exe，装在 ...\Programs\Kanpan）。AppId 没变，新的安装程序覆盖旧的：
; 装过旧版的接着装在原来的文件夹里（Inno Setup 默认沿用上次的安装位置），旧的程序文件和快捷方式在 [InstallDelete] 里删掉。
; 这个文件要用带 BOM 的 UTF-8 保存，Inno Setup 才能正确读出中文。

#define AppName "QPan金融终端"
#define AppVersion "0.2.0"
#define AppExe "QPan-Terminal.exe"
; 改名以前的名字：覆盖安装时把它们留下的程序文件和快捷方式删掉，开始菜单和桌面上不留两个入口
#define OldAppName "看盘助手"
#define OldAppExe "Kanpan.exe"

[Setup]
AppId={{936C1279-3812-41C9-9920-B005D1698067}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppName}
DefaultDirName={autopf}\QPan-Terminal
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\..\dist
OutputBaseFilename=QPan-Terminal-{#AppVersion}-windows-setup
SetupIconFile=kanpan.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Languages]
; Inno Setup 6 自带的语言里没有简体中文：打包前把它的官方源码仓库里对应版本的 ChineseSimplified.isl 下载到
; 这个文件旁边（GitHub Actions 里自动做）；找不到就退回英文界面
#if FileExists(AddBackslash(SourcePath) + "ChineseSimplified.isl")
Name: "chs"; MessagesFile: "ChineseSimplified.isl"
#elif FileExists(AddBackslash(CompilerPath) + "Languages\ChineseSimplified.isl")
Name: "chs"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
#else
Name: "en"; MessagesFile: "compiler:Default.isl"
#endif

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\..\dist\QPan-Terminal\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; 装文件之前做（这时 CloseApplications 已经把在运行的旧程序关掉了）。快捷方式的位置和旧版建的时候一样：
; 覆盖安装沿用上次的权限（只给自己装还是给所有人装），{autoprograms}、{autodesktop} 指的是同一处。
Type: files; Name: "{app}\{#OldAppExe}"
Type: files; Name: "{autoprograms}\{#OldAppName}.lnk"
Type: files; Name: "{autodesktop}\{#OldAppName}.lnk"

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; AppUserModelID: "Kanpan.StockAgent"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon; AppUserModelID: "Kanpan.StockAgent"

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

; 卸载时不删数据目录（%APPDATA%\QPan金融终端，装过旧版的是 %APPDATA%\看盘助手）：那里是自选股、对话记录和接入的 API 设置，重装后还能接着用
