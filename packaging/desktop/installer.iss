; 看盘助手的 Windows 安装程序（Inno Setup 6）。在项目根目录先用 PyInstaller 打出 dist\Kanpan\，再运行：
;   iscc packaging\desktop\installer.iss
; 生成 dist\看盘助手-<版本>-windows-setup.exe。GitHub Actions 里的步骤见 .github/workflows/build.yml。
; 默认装到当前用户的目录（%LOCALAPPDATA%\Programs\Kanpan），不需要管理员权限。
; 这个文件要用带 BOM 的 UTF-8 保存，Inno Setup 才能正确读出中文。

#define AppName "看盘助手"
#define AppVersion "0.1.0"
#define AppExe "Kanpan.exe"

[Setup]
AppId={{936C1279-3812-41C9-9920-B005D1698067}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppName}
DefaultDirName={autopf}\Kanpan
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\..\dist
OutputBaseFilename=看盘助手-{#AppVersion}-windows-setup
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
Source: "..\..\dist\Kanpan\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; AppUserModelID: "Kanpan.StockAgent"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon; AppUserModelID: "Kanpan.StockAgent"

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

; 卸载时不删 %APPDATA%\看盘助手：那里是自选股、对话记录和接入的 API 设置，重装后还能接着用
