; Inno Setup script for NetTally (per-user install, no admin rights needed)
#ifndef MyAppVersion
  #define MyAppVersion "0.0.0"
#endif

[Setup]
AppId={{6B3E1C52-4D7A-4E7F-9C21-5A0F2D8B7E41}
AppName=NetTally
AppVersion={#MyAppVersion}
AppPublisher=AAAxianyu
AppPublisherURL=https://github.com/AAAxianyu/nettally
DefaultDirName={localappdata}\Programs\NetTally
DisableDirPage=auto
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ChangesEnvironment=yes
OutputDir=..\..\dist
OutputBaseFilename=NetTally-{#MyAppVersion}-windows-x64-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\nettallyw.exe

[Files]
Source: "..\..\dist\nettally.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\dist\nettallyw.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\NetTally"; Filename: "{app}\nettallyw.exe"; Parameters: "detail"
Name: "{autoprograms}\NetTally Widget"; Filename: "{app}\nettallyw.exe"; Parameters: "widget"

[Registry]
; add install dir to the user PATH so "nettally status" works in a terminal
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; \
  ValueData: "{olddata};{app}"; Check: NeedsAddPath(ExpandConstant('{app}'))

[Run]
Filename: "{app}\nettallyw.exe"; Parameters: "install"; Flags: runhidden waituntilterminated; \
  StatusMsg: "Starting NetTally..."

[UninstallRun]
Filename: "{app}\nettallyw.exe"; Parameters: "uninstall"; Flags: runhidden waituntilterminated; \
  RunOnceId: "NetTallyUninstall"

[Code]
function NeedsAddPath(Param: string): boolean;
var
  OrigPath: string;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', OrigPath) then
  begin
    Result := True;
    exit;
  end;
  Result := Pos(';' + Uppercase(Param) + ';', ';' + Uppercase(OrigPath) + ';') = 0;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  { stop a running sampler / widget so the executables can be replaced on upgrade }
  if FileExists(ExpandConstant('{app}\nettallyw.exe')) then
    Exec(ExpandConstant('{app}\nettallyw.exe'), 'stop', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(1000);
  Result := '';
end;
