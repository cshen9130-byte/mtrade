#ifndef MyAppVersion
#define MyAppVersion "1.0.0"
#endif

[Setup]
AppId={{A7C3E1B2-4F58-4D1A-9C6E-8B2D0F4A6E31}
AppName=子账户深度观测分析及量化交易系统
AppVersion={#MyAppVersion}
AppPublisher=Mom Live
DefaultDirName={autopf}\MomLive
DefaultGroupName=子账户深度观测分析及量化交易系统
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=mom-live-setup
SetupIconFile=..\assets\logo.ico
UninstallDisplayIcon={app}\MomLive.exe
UninstallDisplayName=子账户深度观测分析及量化交易系统
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
MinVersion=10.0

[Languages]
Name: "chinesesimp"; MessagesFile: "ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\MomLive\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\子账户深度观测分析及量化交易系统"; Filename: "{app}\MomLive.exe"
Name: "{group}\卸载 子账户深度观测分析及量化交易系统"; Filename: "{uninstallexe}"
Name: "{autodesktop}\子账户深度观测分析及量化交易系统"; Filename: "{app}\MomLive.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\MomLive.exe"; Description: "启动 子账户深度观测分析及量化交易系统"; Flags: nowait postinstall skipifsilent runascurrentuser
