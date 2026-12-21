; ArdSAVE53 Windows kurulum dosyası (Inno Setup)
#define AppVer GetEnv("APPVER")
[Setup]
AppName=ArdSAVE53
AppVersion={#AppVer}
AppPublisher=Arda Tüfekçi
AppPublisherURL=https://ardatufekci.com.tr
DefaultDirName={autopf}\ArdSAVE53
DefaultGroupName=ArdSAVE53
UninstallDisplayIcon={app}\ArdSAVE53.exe
SetupIconFile=assets\icon.ico
OutputDir=dist
OutputBaseFilename=ArdSAVE53-Windows-Kurulum
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "tr"; MessagesFile: "compiler:Languages\Turkish.isl"

[Tasks]
Name: "desktopicon"; Description: "Masaüstüne kısayol oluştur"; GroupDescription: "Kısayollar:"

[Files]
Source: "dist\ArdSAVE53\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\ArdSAVE53"; Filename: "{app}\ArdSAVE53.exe"
Name: "{autodesktop}\ArdSAVE53"; Filename: "{app}\ArdSAVE53.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\ArdSAVE53.exe"; Description: "ArdSAVE53'ü başlat"; Flags: nowait postinstall skipifsilent
