; AUTO-MAS Inno Setup script.
; VERSION_TAG / GITHUB_WORKSPACE are provided by the build workflow environment.

#define MyAppName "AUTO-MAS"
#define MyAppVersion GetEnv("VERSION_TAG")
#define MyAppPublisher "AUTO-MAS Team"
#define MyAppURL "https://auto-mas.top/"
#define MyAppExeName "AUTO-MAS.exe"
#define MyAppPath GetEnv("GITHUB_WORKSPACE") + "\frontend\dist\win-unpacked"
#define RootPath GetEnv("GITHUB_WORKSPACE")

[Setup]
AppId={{D116A92A-E174-4699-B777-61C5FD837B19}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
DefaultDirName={autopf}\{#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
LicenseFile={#RootPath}\LICENSE
PrivilegesRequired=admin
OutputDir={#RootPath}
OutputBaseFilename=AUTO-MAS-Setup
SetupIconFile={#RootPath}\res\icons\AUTO-MAS.ico
SolidCompression=yes
WizardStyle=modern
AppMutex=AUTO_MAS_Installer_Mutex
CloseApplications=yes
CloseApplicationsFilter=AUTO-MAS.exe
RestartApplications=no

[Languages]
Name: "Chinese"; MessagesFile: "{#RootPath}\res\docs\ChineseSimplified.isl"
Name: "English"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#MyAppPath}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall runascurrentuser

[Code]

function ReadInstalledVersion(): String;
var
  Value: String;
begin
  Result := '';
  if RegQueryStringValue(HKLM, 'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{D116A92A-E174-4699-B777-61C5FD837B19}_is1', 'DisplayVersion', Value) then
    Result := Value
  else if RegQueryStringValue(HKCU, 'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{D116A92A-E174-4699-B777-61C5FD837B19}_is1', 'DisplayVersion', Value) then
    Result := Value;
end;

function VersionComponent(const Value: String; Index: Integer): Integer;
var
  Cursor, Start, Part, Dot: Integer;
  Text: String;
begin
  Cursor := 1;
  Start := 1;
  Part := 0;
  while (Cursor <= Length(Value)) and (Part < Index) do begin
    if Value[Cursor] = '.' then begin
      Inc(Part);
      Start := Cursor + 1;
    end;
    Inc(Cursor);
  end;
  if Part <> Index then begin
    Result := 0;
    exit;
  end;
  Dot := Pos('.', Copy(Value, Start, Length(Value) - Start + 1));
  if Dot = 0 then
    Text := Copy(Value, Start, Length(Value) - Start + 1)
  else
    Text := Copy(Value, Start, Dot - 1);
  if (Index = 0) and (Length(Text) > 0) and (Text[1] = 'v') then
    Delete(Text, 1, 1);
  Result := StrToIntDef(Text, 0);
end;

function CompareVersions(const Left, Right: String): Integer;
var
  Index, LeftPart, RightPart, LeftPreNumber, RightPreNumber, LeftDot, RightDot: Integer;
  LeftPreText, RightPreText: String;
  LeftPre, RightPre: Boolean;
begin
  for Index := 0 to 2 do begin
    LeftPart := VersionComponent(Left, Index);
    RightPart := VersionComponent(Right, Index);
    if LeftPart < RightPart then begin Result := -1; exit; end;
    if LeftPart > RightPart then begin Result := 1; exit; end;
  end;
  LeftPre := Pos('-', Left) > 0;
  RightPre := Pos('-', Right) > 0;
  if LeftPre <> RightPre then begin
    if LeftPre then Result := -1 else Result := 1;
    exit;
  end;
  if not LeftPre then begin
    Result := 0;
    exit;
  end;
  LeftPreText := Copy(Left, Pos('-', Left) + 1, Length(Left));
  RightPreText := Copy(Right, Pos('-', Right) + 1, Length(Right));
  LeftDot := Pos('.', LeftPreText);
  RightDot := Pos('.', RightPreText);
  if LeftDot > 0 then begin
    LeftPreNumber := StrToIntDef(Copy(LeftPreText, LeftDot + 1, Length(LeftPreText)), 0);
    Delete(LeftPreText, LeftDot, Length(LeftPreText));
  end else
    LeftPreNumber := 0;
  if RightDot > 0 then begin
    RightPreNumber := StrToIntDef(Copy(RightPreText, RightDot + 1, Length(RightPreText)), 0);
    Delete(RightPreText, RightDot, Length(RightPreText));
  end else
    RightPreNumber := 0;
  if CompareText(LeftPreText, RightPreText) < 0 then Result := -1
  else if CompareText(LeftPreText, RightPreText) > 0 then Result := 1
  else if LeftPreNumber < RightPreNumber then Result := -1
  else if LeftPreNumber > RightPreNumber then Result := 1
  else Result := 0;
end;

function InitializeSetup(): Boolean;
var
  InstalledVersion: String;
begin
  Result := True;
  if CheckForMutexes('AUTO_MAS_Installer_Mutex') then begin
    MsgBox('请先退出正在运行的 AUTO-MAS 或安装程序，再继续安装。', mbError, MB_OK);
    Result := False;
    exit;
  end;
  InstalledVersion := ReadInstalledVersion();
  if (InstalledVersion <> '') and (CompareVersions(InstalledVersion, '{#MyAppVersion}') >= 0) then begin
    MsgBox('已安装版本 ' + InstalledVersion + ' 不低于目标版本 {#MyAppVersion}，安装已停止。', mbInformation, MB_OK);
    Result := False;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DelTree(ExpandConstant('{app}'), True, True, True);
  end;
end;
