; The Windows installer. build_windows.py compiles it, and passes Version, Source and Output.
; Everything it installs goes into {app}\app. The library, settings and pairings are in
; %LOCALAPPDATA%\TuneLink, which neither setup nor uninstall touches.

[Setup]
; Never change AppId: it is how setup recognises an installed TuneLink.
AppId={{7E0E6B3C-3B0B-4E57-9A5C-6D2C0B8C51F4}
AppName=TuneLink
AppVersion={#Version}
AppVerName=TuneLink {#Version}
AppPublisher=SoggyBrisket
AppPublisherURL=https://github.com/SoggyBrisket/YT-DLP-TuneLink
VersionInfoVersion={#Version}
SetupArchitecture=x64
ArchitecturesAllowed=x64compatible
MinVersion=10.0.17763
; For this Windows user only, so neither setup nor an update asks for an administrator.
PrivilegesRequired=lowest
DefaultDirName={autopf}\TuneLink
DisableDirPage=auto
DisableProgramGroupPage=yes
WizardStyle=modern dynamic
SetupIconFile={#Source}\app\tunelink.ico
UninstallDisplayIcon={app}\app\tunelink.ico
UninstallDisplayName=TuneLink
; Made by __main__.py while TuneLink runs.
AppMutex=TuneLinkRunning
CloseApplications=yes
RestartApplications=no
Compression=lzma2/max
SolidCompression=yes
OutputDir={#Output}
OutputBaseFilename=TuneLink-{#Version}-setup

[Tasks]
Name: desktopicon; Description: "{cm:CreateDesktopIcon}"

[InstallDelete]
; The old program goes first, or parts that a new version no longer has would stay.
Type: filesandordirs; Name: "{app}\app\python"; Check: IsOurs
Type: filesandordirs; Name: "{app}\app\licences"; Check: IsOurs

[Files]
Source: "{#Source}\app\*"; DestDir: "{app}\app"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\TuneLink"; Filename: "{app}\app\python\pythonw.exe"; Parameters: "-I -m tunelink"; WorkingDir: "{app}"; IconFilename: "{app}\app\tunelink.ico"; AppUserModelID: "SoggyBrisket.TuneLink"
Name: "{autodesktop}\TuneLink"; Filename: "{app}\app\python\pythonw.exe"; Parameters: "-I -m tunelink"; WorkingDir: "{app}"; IconFilename: "{app}\app\tunelink.ico"; AppUserModelID: "SoggyBrisket.TuneLink"; Tasks: desktopicon

[Registry]
; The app makes this entry while podcasts are watched for (ui/background.py). It goes with the app.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "TuneLink"; Flags: uninsdeletevalue dontcreatekey

[Run]
Filename: "{app}\app\python\pythonw.exe"; Parameters: "-I -m tunelink"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,TuneLink}"; Flags: postinstall nowait skipifsilent
Filename: "{app}\app\python\pythonw.exe"; Parameters: "-I -m tunelink"; WorkingDir: "{app}"; Flags: nowait; Check: IsUpdate

[UninstallDelete]
; Python writes compiled copies of its files here.
Type: filesandordirs; Name: "{app}\app\python"

[Code]
function IsUpdate: Boolean;
begin
  Result := ExpandConstant('{param:UPDATE|0}') = '1';
end;

function IsOurs: Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\app\python\Lib\site-packages\tunelink\__init__.py'));
end;

function InitializeSetup: Boolean;
var
  Tries: Integer;
begin
  { TuneLink starts its own update and then closes. That takes a moment. }
  if IsUpdate then
    for Tries := 1 to 240 do
    begin
      if not CheckForMutexes('TuneLinkRunning') then
        Break;
      Sleep(250);
    end;
  Result := True;
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
var
  Data: String;
begin
  Data := ExpandConstant('{localappdata}\TuneLink');
  if (Step = usPostUninstall) and DirExists(Data) and not UninstallSilent then
    MsgBox('Your music and library were kept. They are in' + #13#10 + Data + #13#10#13#10 +
      'Delete that folder too if you don''t want them any more.', mbInformation, MB_OK);
end;
