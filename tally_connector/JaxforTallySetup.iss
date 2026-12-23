#define AppName "Jaxfor Tally Connector"
[Setup]
AppId={{1B24D53F-895E-4C22-904E-8706F7B08D23}
AppName={#AppName}
AppVersion=1.0.0
DefaultDirName={localappdata}\Programs\Jaxfor Tally Connector
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=JaxforTallySetup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
UninstallDisplayIcon={app}\ClearbookConnector.exe

[Files]
Source: "dist\ClearbookConnector.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\Jaxfor Tally Connector"; Filename: "{app}\ClearbookConnector.exe"
Name: "{userdesktop}\Jaxfor Tally Connector"; Filename: "{app}\ClearbookConnector.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Run]
Filename: "{app}\ClearbookConnector.exe"; Description: "Open the Tally connection wizard"; Flags: nowait postinstall skipifsilent
