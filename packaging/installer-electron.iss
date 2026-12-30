; 九日AI剪辑 Electron 薄壳安装器（Inno Setup 6）
;
; 与旧 installer.iss 的共同点：都用「payload.bin + 随包 node 解包器」，
; 因为 legacy 的 pnpm 深路径在每用户安装根目录下必然超 259 UTF-16 单元。
; 与旧 installer.iss 的区别：
;   - 不再预检/安装 WebView2（Electron 自带 Chromium）；
;   - 载荷是 scripts/build_electron_installer_payload.py 的**干净载荷**，
;     不是 electron-builder 的 win-unpacked（那里混着 data/、launch.log、启动.bat）；
;   - AppVersion / BuildId / PayloadDir / OutputDir 必须由构建脚本传入，
;     缺一即编译失败（防止打错版本、防止写回旧候选目录）。

#ifndef AppVersion
  #error AppVersion 未定义：请用 ISCC /DAppVersion=2.2.2 传入
#endif
#ifndef PayloadRoot
  #error PayloadRoot 未定义：请用 ISCC /DPayloadRoot=<payload.bin 所在目录> 传入
#endif
#ifndef OutputDir
  #error OutputDir 未定义：请用 ISCC /DOutputDir=<dist/electron-remediation/<RunId>/install> 传入
#endif
#ifndef BuildId
  #define BuildId "unknown"
#endif

#define AppName "九日AI剪辑"
#define AppPublisher "Jiuri"
#define AppExeName "九日AI剪辑.exe"

#ifdef InstallerFixture
  #define AppId "JiuriElectronInstallerFixture-Only"
#else
  #define AppId "{{9F1C2E8A-7C4D-4B3E-9A21-2B7D6E5C1A44}"
#endif

[Setup]
AppId={#AppId}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion} ({#BuildId})
AppPublisher={#AppPublisher}
; 安装根目录必须短：载荷里最长相对路径 234 单元，259 的上限只剩 25 给根目录。
; 沿用旧安装器的做法——取 USERPROFILE 的 8.3 短名 + \J2。
DefaultDirName={code:ShortInstallRoot}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir={#OutputDir}
OutputBaseFilename=九日AI剪辑_Setup_{#AppVersion}_electron
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
#ifdef InstallerFixture
CreateUninstallRegKey=no
#endif
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
UninstallDisplayIcon={app}\{#AppExeName}
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
VersionInfoVersion={#AppVersion}.0
VersionInfoProductName={#AppName}
VersionInfoCompany={#AppPublisher}

[Languages]
; 语言文件随仓库走（packaging/ChineseSimplified.isl，源自 Inno Setup 非官方翻译）：
; 标准 Inno 安装不带中文语言文件，引用 compiler:Languages 在干净机器/CI 上编译必挂。
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"; Flags: unchecked

[Files]
; 解包器与载荷只在需要时解到 {tmp}，不落进安装目录
Source: "{#PayloadRoot}\payload.bin"; DestDir: "{tmp}"; Flags: dontcopy
Source: "{#PayloadRoot}\payload-manifest.json"; DestDir: "{tmp}"; Flags: dontcopy
Source: "{#PayloadRoot}\node.exe"; DestDir: "{tmp}"; Flags: dontcopy
; 预检阶段要在 {tmp} 里直接跑解包器，所以同一个 .cjs 必须再声明一份带 dontcopy 的临时副本。
; 只声明下面那份 {app}\.installer 的常驻副本时，PrepareToInstall 里的
; ExtractTemporaryFile('installer-payload.cjs') 会因为没有 dontcopy 标志在安装时直接失败
; ——这是「正常安装与兼容模式都装不上」的真实原因，不是环境差异。
Source: "..\packaging\extras\installer-payload.cjs"; DestDir: "{tmp}"; Flags: dontcopy
; 卸载时还要用解包器，所以这一份常驻安装目录（13 KB）
Source: "..\packaging\extras\installer-payload.cjs"; DestDir: "{app}\.installer"; Flags: ignoreversion

[Icons]
#ifndef InstallerFixture
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon
#endif

[Run]
Filename: "{app}\{#AppExeName}"; Description: "启动 {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; 解包器自己的收据目录；用户数据目录（%LOCALAPPDATA%\JiuriAIEdit）不在这里
Type: filesandordirs; Name: "{app}\.installer"

[Code]
var
  PayloadPublished: Boolean;
  SetupCompleted: Boolean;

function SetEnvironmentVariable(Name: String; Value: String): Boolean;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';

{ Chromium 沙箱在非 ASCII 程序路径下启动即崩（0x80000003，官方 Electron 45 空应用实测复现，
  ASCII 路径下同一二进制正常）。所以安装目录必须全 ASCII。 }
function IsAsciiPath(Value: String): Boolean;
var
  I: Integer;
begin
  Result := True;
  for I := 1 to Length(Value) do
    if Ord(Value[I]) > 127 then
    begin
      Result := False;
      Exit;
    end;
end;

function ShortInstallRoot(Param: String): String;
begin
  Result := AddBackslash(GetShortName(GetEnv('USERPROFILE'))) + 'J2';
  { 中文用户名且卷上没开 8.3 短名时，短路径仍含中文，退回系统盘根下的短目录 }
  if not IsAsciiPath(Result) then
    Result := ExpandConstant('{sd}') + '\J2';
end;

function PayloadArgs(Mode: String): String;
begin
  Result := '"' + ExpandConstant('{tmp}\installer-payload.cjs') + '" ' + Mode +
    ' --root "' + WizardDirValue + '" --manifest "' +
    ExpandConstant('{tmp}\payload-manifest.json') + '" --result "' +
    ExpandConstant('{tmp}\installer-path-result.json') + '"';
end;

function RunPayload(Mode: String): String;
var
  ExitCode: Integer;
  Detail: AnsiString;
  Args: String;
  TempRoot: String;
begin
  Result := '';
  { 不让继承来的 Node 预加载路径影响随包解包器 }
  SetEnvironmentVariable('NODE_OPTIONS', '');
  SetEnvironmentVariable('NODE_PATH', '');
  Args := PayloadArgs(Mode);
  if Mode = 'preflight' then
  begin
    { 中文用户名下临时目录往往带非 ASCII 字符。优先把短路径交给解包器，
      短路径取不到（卷上没开 8.3）才退回原值，避免「同一份安装包在英文机器上过、在中文机器上挂」。
      注意：Pascal 花括号注释不能再嵌套花括号，否则内层右花括号会提前结束注释。 }
    TempRoot := GetShortName(ExpandConstant('{tmp}'));
    if TempRoot = '' then
      TempRoot := ExpandConstant('{tmp}');
    Args := Args + ' --temp-root "' + TempRoot + '"';
  end;
  if Mode = 'install' then
    Args := Args + ' --payload "' + ExpandConstant('{tmp}\payload.bin') + '"';
  if not Exec(ExpandConstant('{tmp}\node.exe'), Args, ExpandConstant('{tmp}'),
      SW_HIDE, ewWaitUntilTerminated, ExitCode) then
    Result := '随包解包器启动失败。请查看安装日志。'
  else if ExitCode <> 0 then
  begin
    if LoadStringFromFile(ExpandConstant('{tmp}\installer-path-result.json'), Detail) then
      Result := String(Detail)
    else
      Result := '解包器返回错误 ' + IntToStr(ExitCode);
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = wpSelectDir) and not IsAsciiPath(WizardDirValue) then
  begin
    MsgBox('安装目录不能包含中文或其它非 ASCII 字符（程序的安全沙箱在这类路径下无法启动）。' + #13#10 +
      '请改用例如 C:\J2 或 D:\Apps\Jiuri 这样的纯英文路径。', mbError, MB_OK);
    Result := False;
  end;
end;

{ 自动更新：旧程序拉起安装器后自己退出。安装器先等它（/JIURIWAITPID）真正退出，
  否则旧目录里的文件还被占着，整目录改名会失败。最多等 60 秒。 }
function OpenProcess(Access: DWORD; Inherit: BOOL; Pid: DWORD): THandle;
  external 'OpenProcess@kernel32.dll stdcall';
function WaitForSingleObject(Handle: THandle; Ms: DWORD): DWORD;
  external 'WaitForSingleObject@kernel32.dll stdcall';
function CloseHandle(Handle: THandle): BOOL;
  external 'CloseHandle@kernel32.dll stdcall';

procedure WaitForCallerExit();
var
  Pid: Integer;
  H: THandle;
begin
  Pid := StrToIntDef(ExpandConstant('{param:JIURIWAITPID|0}'), 0);
  if Pid <= 0 then Exit;
  H := OpenProcess($00100000 { SYNCHRONIZE }, False, Pid);
  if H = 0 then
  begin
    Log('caller pid ' + IntToStr(Pid) + ' already gone');
    Exit;
  end;
  if WaitForSingleObject(H, 60000) = 0 then
    Log('caller pid ' + IntToStr(Pid) + ' exited')
  else
    Log('caller pid ' + IntToStr(Pid) + ' still running after 60s');
  CloseHandle(H);
  { 壳退出前已 STOP 后端；再给子进程一点时间释放文件句柄 }
  Sleep(2000);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  { 进程当前目录会锁住目录：从安装目录里双击安装包、或旧程序拉起安装器时，
    当前目录就在要整体改名的安装目录里，改名会 EBUSY。先切到临时目录。 }
  SetCurrentDir(ExpandConstant('{tmp}'));
  WaitForCallerExit();
  if not IsAsciiPath(WizardDirValue) then
  begin
    Result := '安装目录不能包含中文或其它非 ASCII 字符（程序的安全沙箱在这类路径下无法启动）。' + #13#10 +
      '请改用例如 C:\J2 或 D:\Apps\Jiuri 这样的纯英文路径。' + #13#10 + '当前：' + WizardDirValue;
    Exit;
  end;
  ExtractTemporaryFile('node.exe');
  ExtractTemporaryFile('installer-payload.cjs');
  ExtractTemporaryFile('payload-manifest.json');
  Result := RunPayload('preflight');
  if Result <> '' then
    Result := '安装路径或空间预检失败；请选择更短的、当前用户可写的独立目录。' + #13#10 + Result;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Failure: String;
begin
  if CurStep = ssInstall then
  begin
    ExtractTemporaryFile('payload.bin');
    Failure := RunPayload('install');
    if Failure <> '' then
      RaiseException('完整 payload 安装失败（旧目录保留，暂存目录已尽力清理）：' + #13#10 + Failure);
    PayloadPublished := True;
  end;
  if CurStep = ssDone then
    SetupCompleted := True;
end;

{ 自动更新（/JIURIRELAUNCH=1）：不管装没装上都把程序重新打开——
  装上了就是新版；失败已回滚，打开的是旧版，旧版启动时会告诉用户「没有装上」。 }
procedure RelaunchAfterUpdate();
var
  Dir, Exe, DataDir, Params: String;
  Code: Integer;
begin
  if ExpandConstant('{param:JIURIRELAUNCH|0}') <> '1' then Exit;
  Dir := ExpandConstant('{param:DIR|}');
  if Dir = '' then Exit;
  Exe := AddBackslash(Dir) + '{#AppExeName}';
  if not FileExists(Exe) then
  begin
    Log('relaunch skipped, missing ' + Exe);
    Exit;
  end;
  { 旧程序是用 --data-dir 启动的：带回同一个数据目录，不然会打开默认库 }
  Params := '';
  DataDir := ExpandConstant('{param:JIURIDATADIR|}');
  if DataDir <> '' then
  begin
    { 结尾反斜杠会把右引号转义掉（C 运行时命令行规则） }
    if (Length(DataDir) > 3) and (DataDir[Length(DataDir)] = '\') then
      DataDir := Copy(DataDir, 1, Length(DataDir) - 1);
    Params := '"--data-dir=' + DataDir + '"';
  end;
  if ExecAsOriginalUser(Exe, Params, Dir, SW_SHOWNORMAL, ewNoWait, Code) then
    Log('relaunched ' + Exe)
  else
    Log('relaunch failed ' + Exe);
end;

procedure DeinitializeSetup();
var
  Failure: String;
begin
  if PayloadPublished and not SetupCompleted then
  begin
    { Inno 的注册表/快捷方式/文件回滚先完成，再把旧目录换回来。
      全新安装失败时新树以 .saved- 后缀保留，不静默销毁。 }
    Failure := RunPayload('abort');
    if Failure <> '' then
      Log('PAYLOAD ROLLBACK FAILED: ' + Failure)
    else
      Log('Payload rolled back; failed new tree retained with .saved- suffix.');
  end;
  RelaunchAfterUpdate();
end;

function InitializeUninstall(): Boolean;
begin
  SetEnvironmentVariable('NODE_OPTIONS', '');
  SetEnvironmentVariable('NODE_PATH', '');
  Result := True;
end;

{ 解包器删不掉的（它自己就是安装目录里的 node.exe），由这里补删。
  行格式：F <相对路径> 删文件；D <相对路径> 删空目录（清单里最深的排在前面）。 }
function ApplyPendingDeletes(Root: String; ListPath: String): Integer;
var
  Lines: TArrayOfString;
  I, Done: Integer;
  Line, Rel: String;
begin
  Done := 0;
  if not FileExists(ListPath) then
  begin
    Result := 0;
    Exit;
  end;
  if not LoadStringsFromFile(ListPath, Lines) then
  begin
    Log('pending delete list unreadable: ' + ListPath);
    Result := 0;
    Exit;
  end;
  for I := 0 to GetArrayLength(Lines) - 1 do
  begin
    Line := Trim(Lines[I]);
    if Length(Line) > 2 then
    begin
      Rel := Copy(Line, 3, Length(Line) - 2);
      StringChangeEx(Rel, '/', '\', True);
      if Copy(Line, 1, 2) = 'F ' then
      begin
        if DeleteFile(Root + '\' + Rel) then
          Inc(Done)
        else
          Log('pending file delete failed: ' + Rel);
      end
      else if Copy(Line, 1, 2) = 'D ' then
      begin
        if RemoveDir(Root + '\' + Rel) then
          Inc(Done);
      end;
    end;
  end;
  Result := Done;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Node, Helper, Manifest, ResultFile, Args, Pending: String;
  ExitCode: Integer;
begin
  if CurUninstallStep = usUninstall then
  begin
    { 用安装目录里自带的 node 跑 remove：只删与清单逐字节一致的随包文件，
      用户自己放进去的东西和改过的文件都留下。 }
    Node := ExpandConstant('{app}\resources\backend\legacy\vendor\hypit\node\node.exe');
    Helper := ExpandConstant('{app}\.installer\installer-payload.cjs');
    Manifest := ExpandConstant('{app}\.installer\receipt.json');
    ResultFile := ExpandConstant('{tmp}\jiuri-uninstall-result.json');
    Pending := ExpandConstant('{tmp}\jiuri-pending-delete.txt');
    if FileExists(Node) and FileExists(Helper) and FileExists(Manifest) then
    begin
      Args := '"' + Helper + '" remove --root "' + ExpandConstant('{app}') +
        '" --manifest "' + Manifest + '" --result "' + ResultFile +
        '" --pending "' + Pending + '"';
      if Exec(Node, Args, ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ExitCode) then
        Log('payload remove exit=' + IntToStr(ExitCode))
      else
        Log('payload remove could not start');
      { node.exe 此时已退出，映射解除，补删才会成功 }
      Log('pending deletes applied=' + IntToStr(ApplyPendingDeletes(ExpandConstant('{app}'), Pending)));
    end
    else
      Log('payload remove skipped: node/helper/receipt missing');
  end;
  if (CurUninstallStep = usPostUninstall) and not UninstallSilent then
  begin
    MsgBox('程序已卸载。' + #13#10 +
      '用户配置与任务记录保留在 %LOCALAPPDATA%\JiuriAIEdit，' + #13#10 +
      '素材与输出视频未被删除。', mbInformation, MB_OK);
  end;
end;
