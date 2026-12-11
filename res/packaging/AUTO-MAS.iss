; AUTO-MAS Inno Setup script.
; VERSION_TAG / GITHUB_WORKSPACE are provided by the build workflow environment.

#define MyAppName "AUTO-MAS"
#define MyAppVersion GetEnv("VERSION_TAG")
#define MyAppPublisher "AUTO-MAS Team"
#define MyAppURL "https://auto-mas.top/"
#define MyAppExeName "AUTO-MAS.exe"
#define MyAppPath GetEnv("GITHUB_WORKSPACE") + "\frontend\dist\win-unpacked"
#define RootPath GetEnv("GITHUB_WORKSPACE")
#define ExpectedMainHash GetSHA256OfFile(MyAppPath + "\AUTO-MAS.exe")
#define ExpectedAsarHash GetSHA256OfFile(MyAppPath + "\resources\app.asar")
#define ExpectedRuntimeHash GetSHA256OfFile(MyAppPath + "\resources\auto-mas-runtime.exe")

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
; 沿用 Inno 默认的 *.exe,*.dll,*.chm，覆盖主程序、Runtime、启动探针及 Electron DLL。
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

function RegisteredInstallDir(): String;
begin
  Result := '';
  if not RegQueryStringValue(HKLM, 'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{D116A92A-E174-4699-B777-61C5FD837B19}_is1', 'InstallLocation', Result) then
    if not RegQueryStringValue(HKCU, 'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{D116A92A-E174-4699-B777-61C5FD837B19}_is1', 'InstallLocation', Result) then
      Result := '';
end;

// 上次安装没走到结束时安装目录会留着标记（见 CurStepChanged），标记内容是那次安装的目标版本。
// 返回 True 表示 Dir 下有标记；Target 为标记里记的目标版本。
function ReadInterruptedInstall(const Dir: String; var Target: String): Boolean;
var
  Content: AnsiString;
begin
  Result := False;
  Target := '';
  if (Dir = '') or not FileExists(AddBackslash(Dir) + '.auto-mas-installing') then
    exit;
  Result := True;
  if LoadStringFromFile(AddBackslash(Dir) + '.auto-mas-installing', Content) then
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

function FileMatchesHash(const Filename, ExpectedHash: String): Boolean;
begin
  Result := False;
  if not FileExists(Filename) then
    exit;
  try
    Result := CompareText(GetSHA256OfFile(Filename), ExpectedHash) = 0;
  except
    Result := False;
  end;
end;

function InstalledFilesAreComplete(): Boolean;
var
  InstallDir: String;
begin
  InstallDir := AddBackslash(ExpandConstant('{app}'));
  Result :=
    FileMatchesHash(InstallDir + 'AUTO-MAS.exe', '{#ExpectedMainHash}') and
    FileMatchesHash(InstallDir + 'resources\app.asar', '{#ExpectedAsarHash}') and
    FileMatchesHash(InstallDir + 'resources\auto-mas-runtime.exe', '{#ExpectedRuntimeHash}');
end;

function InitializeSetup(): Boolean;
var
  InstalledVersion, InterruptedTarget: String;
  Order: Integer;
begin
  Result := True;
  // 运行中的 AUTO-MAS 由 CloseApplications 处理，并发安装程序由 SetupMutex 拦截。
  // 这里只按卸载登记做正常的版本拦截；中断标记的目标版本在 PrepareToInstall 里对实际安装目录查。
  InstalledVersion := ReadInstalledVersion();
  if InstalledVersion = '' then
    exit;
  Order := CompareVersions(InstalledVersion, '{#MyAppVersion}');
  // 目标更旧一律拒绝；同版本只在登记目录留有中断标记时放行修复。
  if (Order > 0) or ((Order = 0) and not ReadInterruptedInstall(RegisteredInstallDir(), InterruptedTarget)) then begin
    SuppressibleMsgBox('已安装版本 ' + InstalledVersion + ' 不低于目标版本 {#MyAppVersion}，安装已停止。', mbInformation, MB_OK, IDOK);
    Result := False;
  end;
end;

// Inno 先复制文件、后写卸载登记：中断时登记可能还是旧版本，首次安装中断时甚至没有登记，
// 而目录里已有新版文件。所以在目标目录已定、尚未复制时，直接查实际 {app} 下的标记，
// 按标记里记的目标版本判断，比它旧的安装包一律拒绝（不动标记）。标记读不出版本时不放行：
// 不知道上次装的是哪个版本，就没法判断这次是不是降级。
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  InterruptedTarget: String;
begin
  Result := '';
  if not ReadInterruptedInstall(ExpandConstant('{app}'), InterruptedTarget) then
    exit;
  if InterruptedTarget = '' then
    Result := '这个目录里有上次没有完成的安装，但读不出它的目标版本（' + ExpandConstant('{app}\.auto-mas-installing') + '）。请确认要装的版本不低于上次那次安装后，删除这个文件再重新运行安装程序。'
  else if CompareVersions(InterruptedTarget, '{#MyAppVersion}') > 0 then
    Result := '这个目录里上次没有完成的是 ' + InterruptedTarget + ' 的安装，请用该版本或更新的安装程序重新安装。';
end;

// 覆盖安装期间在安装目录放一个标记，只在安装完整结束（ssPostInstall）时删除。
// 中途取消、失败、断电或被强制结束都会留下标记：桌面端见到它就拒绝启动，安装程序还在跑时
// 提示等待，不在跑时提示重新运行安装程序，不把复制到一半的文件拿去准备环境。
// 标记内容是这次安装的目标版本，供下次安装判断能否接着修复（见 InitializeSetup）；写不成就不开始复制。
procedure CurStepChanged(CurStep: TSetupStep);
var
  Attempt: Integer;
begin
  if CurStep = ssInstall then begin
    InstallingMarker := ExpandConstant('{app}\.auto-mas-installing');
    ForceDirectories(ExpandConstant('{app}'));
    if not SaveStringToFile(InstallingMarker, '{#MyAppVersion}', False) then
      RaiseException('无法写入安装标记 ' + InstallingMarker + '，安装已停止。');
  end else if (CurStep = ssPostInstall) and (InstallingMarker <> '') then begin
    // 用户可以在替换失败对话框中选择跳过。只到达 ssPostInstall 不足以证明关键文件已替换，
    // 先核对编译期清单中的发布文件哈希，失败时保留标记阻止桌面启动。
    if not InstalledFilesAreComplete() then begin
      SuppressibleMsgBox('安装未能完整替换 AUTO-MAS 的关键文件。安装中标记已保留，请关闭占用文件的应用后重新运行安装程序。', mbError, MB_OK, IDOK);
      exit;
    end;
    // 杀软可能短暂占着刚写的文件；删不掉就明说，否则桌面端见到标记会一直拒绝启动。
    for Attempt := 1 to 10 do begin
      if DeleteFile(InstallingMarker) or not FileExists(InstallingMarker) then
        break;
      Sleep(300);
    end;
    if FileExists(InstallingMarker) then
      SuppressibleMsgBox('安装已完成，但无法删除安装中标记 ' + InstallingMarker + '。AUTO-MAS 见到它会拒绝启动，请手动删除这个文件后再启动。', mbError, MB_OK, IDOK);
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
