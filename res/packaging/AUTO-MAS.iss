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
; Setup 自己创建并在整个安装期间持有：拦住第二个安装程序，桌面端也据此判断覆盖安装是否仍在进行。
SetupMutex=AUTO_MAS_Setup_Mutex,Global\AUTO_MAS_Setup_Mutex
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

// 上次安装没走到结束时安装目录会留着标记（见 CurStepChanged），标记内容是那次安装的目标版本。
// 返回 True 表示有标记；Target 为标记里记的目标版本。
function ReadInterruptedInstall(var Target: String): Boolean;
var
  Location: String;
  Content: AnsiString;
begin
  Result := False;
  Target := '';
  if not RegQueryStringValue(HKLM, 'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{D116A92A-E174-4699-B777-61C5FD837B19}_is1', 'InstallLocation', Location) then
    if not RegQueryStringValue(HKCU, 'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{D116A92A-E174-4699-B777-61C5FD837B19}_is1', 'InstallLocation', Location) then
      exit;
  if not FileExists(AddBackslash(Location) + '.auto-mas-installing') then
    exit;
  Result := True;
  if LoadStringFromFile(AddBackslash(Location) + '.auto-mas-installing', Content) then
    Target := Trim(String(Content));
end;

function VersionComponent(const Version: String; Index: Integer): Integer;
var
  Cursor, Start, Part, Dot, Dash: Integer;
  Text, Value: String;
begin
  // 只比较预发布后缀之前的数字核心，否则 5.5.10-beta.1 的第三段会读成 0。
  Value := Version;
  Dash := Pos('-', Value);
  if Dash > 0 then
    Value := Copy(Value, 1, Dash - 1);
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

var
  InstallingMarker: String;

function InitializeSetup(): Boolean;
var
  InstalledVersion, InterruptedTarget: String;
  Interrupted: Boolean;
  Order: Integer;
begin
  Result := True;
  // 运行中的 AUTO-MAS 由 CloseApplications 处理，并发安装程序由 SetupMutex 拦截。
  InstalledVersion := ReadInstalledVersion();
  Interrupted := ReadInterruptedInstall(InterruptedTarget);
  // Inno 先复制文件、后写卸载登记，中断时登记还是旧版本、目录里可能已有新版文件。
  // 有中断标记就按标记里记的目标版本判断，不拿卸载登记猜。
  if Interrupted and (InterruptedTarget <> '') then begin
    if CompareVersions(InterruptedTarget, '{#MyAppVersion}') > 0 then begin
      MsgBox('上次没有完成的是 ' + InterruptedTarget + ' 的安装，请用该版本或更新的安装程序重新安装。', mbInformation, MB_OK);
      Result := False;
    end;
    exit;
  end;
  if InstalledVersion = '' then
    exit;
  Order := CompareVersions(InstalledVersion, '{#MyAppVersion}');
  // 目标更旧一律拒绝；同版本只在上次安装没走到结束（留有标记）时放行修复。
  if (Order > 0) or ((Order = 0) and not Interrupted) then begin
    MsgBox('已安装版本 ' + InstalledVersion + ' 不低于目标版本 {#MyAppVersion}，安装已停止。', mbInformation, MB_OK);
    Result := False;
  end;
end;

// 覆盖安装期间在安装目录放一个标记，只在安装完整结束（ssPostInstall）时删除。
// 中途取消、失败、断电或被强制结束都会留下标记：桌面端见到它就拒绝启动，安装程序还在跑时
// 提示等待，不在跑时提示重新运行安装程序，不把复制到一半的文件拿去准备环境。
// 标记内容是这次安装的目标版本，供下次安装判断能否接着修复（见 InitializeSetup）；写不成就不开始复制。
procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then begin
    InstallingMarker := ExpandConstant('{app}\.auto-mas-installing');
    ForceDirectories(ExpandConstant('{app}'));
    if not SaveStringToFile(InstallingMarker, '{#MyAppVersion}', False) then
      RaiseException('无法写入安装标记 ' + InstallingMarker + '，安装已停止。');
  end else if (CurStep = ssPostInstall) and (InstallingMarker <> '') then begin
    DeleteFile(InstallingMarker);
    InstallingMarker := '';
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DelTree(ExpandConstant('{app}'), True, True, True);
  end;
end;
