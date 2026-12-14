#ifndef MyAppVersion
#define MyAppVersion "1.0.1"
#endif

[Setup]
AppId={{A7C3E1B2-4F58-4D1A-9C6E-8B2D0F4A6E31}
AppName=事件视界量化系统
AppVersion={#MyAppVersion}
AppPublisher=Mom Live
DefaultDirName={autopf}\MomLive
DefaultGroupName=事件视界量化系统
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=mom-live-setup
SetupIconFile=..\assets\logo.ico
UninstallDisplayIcon={app}\MomLive.exe
UninstallDisplayName=事件视界量化系统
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

[InstallDelete]
; A previous build shipped Python 3.12. Replacing the folder does not remove
; those files, and a leftover _psycopg from that build must not stay beside
; the new one.
Type: files; Name: "{app}\_internal\python312.dll"
Type: files; Name: "{app}\_internal\psycopg2\_psycopg.cp312-win_amd64.pyd"
Type: files; Name: "{app}\_internal\psycopg2_binary.libs\libcrypto-3-x64-00fd260ae72c744ee1352e64a568f454.dll"
Type: files; Name: "{app}\_internal\psycopg2_binary.libs\libpq-59fb91041b8033400b68b6f333423fb2.dll"
Type: files; Name: "{app}\_internal\psycopg2_binary.libs\libssl-3-x64-42d016cedaa8505e1c2f3866222613c3.dll"

[Files]
Source: "..\dist\MomLive\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\事件视界量化系统"; Filename: "{app}\MomLive.exe"
Name: "{group}\卸载 事件视界量化系统"; Filename: "{uninstallexe}"
Name: "{autodesktop}\事件视界量化系统"; Filename: "{app}\MomLive.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\MomLive.exe"; Description: "启动 事件视界量化系统"; Flags: nowait postinstall skipifsilent runascurrentuser
