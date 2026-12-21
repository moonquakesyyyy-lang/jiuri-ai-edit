; 九日AI剪辑 v2.0.0 Inno Setup 脚本
; 原则：
; 1. 只装程序，不碰用户数据；卸载只删程序目录，素材与输出目录一律不动。
; 2. 用户配置/日志/任务库在 %LOCALAPPDATA%\JiuriAIEdit，安装目录只读。
; 3. WebView2 运行时缺失时明确提示安装入口，不静默失败。
; 4. 可选签名：通过 /Ssigntool 或环境变量 JIURI_SIGNTOOL 传入，证书不进仓库。

#define AppName "九日AI剪辑"
#ifndef AppVersion
  #define AppVersion "2.0.0"
#endif
#define AppPublisher "Jiuri"
#define AppExeName "九日AI剪辑.exe"
#ifdef InstallerFixture
  #define AppId "JiuriInstallerPathFixture-Only"
#else
  #define AppId "{{9F1C2E8A-7C4D-4B3E-9A21-2B7D6E5C1A44}"
#endif
; Prepare with scripts/build_installer_payload.py or scripts/build_installer.ps1.
; Deliberately no recursive fallback: a missing complete payload is a build error.
#ifndef PayloadDir
  #define PayloadDir "..\dist\installer-payload"
#endif

[Setup]
AppId={#AppId}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
; A short per-user writable root; never a fixed drive root or old installation.
DefaultDirName={code:ShortInstallRoot}
UsePreviousAppDir=no
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist\artifacts
OutputBaseFilename=九日AI剪辑_Setup_v{#AppVersion}
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
ArchitecturesAllowed=x64compatible
#ifdef InstallerFixture
; Fixture never edits this machine's uninstall registry. It still has an uninstaller.
CreateUninstallRegKey=no
#endif
UninstallDisplayIcon={app}\{#AppExeName}
SetupIconFile=..\assets\app.ico
CloseApplications=yes
RestartApplications=no
LicenseFile=..\packaging\LICENSES\INSTALLER-NOTICE.txt

[Languages]
Name: "chinesesimp"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"; Flags: checkedonce

[Files]
; Inno handles only flat bootstrap files. Node writes the complete deep tree.
Source: "{#PayloadDir}\payload.bin"; Flags: dontcopy
Source: "{#PayloadDir}\payload-manifest.json"; Flags: dontcopy
Source: "{#PayloadDir}\node.exe"; Flags: dontcopy
Source: "extras\installer-payload.cjs"; Flags: dontcopy
Source: "{#PayloadDir}\node.exe"; DestDir: "{app}\.installer"; Flags: ignoreversion
Source: "extras\installer-payload.cjs"; DestDir: "{app}\.installer"; Flags: ignoreversion

[UninstallRun]
Filename: "{app}\.installer\node.exe"; Parameters: """{app}\.installer\installer-payload.cjs"" remove --root ""{app}"" --result ""{app}\.installer\uninstall-result.json"""; Flags: runhidden waituntilterminated; RunOnceId: "RemoveVerifiedPayload"

[Icons]
#ifndef InstallerFixture
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{group}\卸载 {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon
#endif

[Run]
Filename: "{app}\{#AppExeName}"; Description: "启动 {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; 只清理安装目录内的运行时缓存，绝不触碰用户数据目录与输出目录
Type: filesandordirs; Name: "{app}\_internal\__pycache__"

[Code]
const
  WebView2Key = 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
var
  PayloadPublished: Boolean;
  SetupCompleted: Boolean;

function SetEnvironmentVariable(Name: String; Value: String): Boolean;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';

function ShortInstallRoot(Param: String): String;
begin
  Result := AddBackslash(GetShortName(GetEnv('USERPROFILE'))) + 'J2';
end;

function PayloadArgs(Mode: String): String;
begin
  Result := '"' + ExpandConstant('{tmp}\installer-payload.cjs') + '" ' + Mode +
    ' --root "' + WizardDirValue + '" --manifest "' +
    ExpandConstant('{tmp}\payload-manifest.json') + '" --result "' +
    ExpandConstant('{tmp}\installer-path-result.json') + '"';
#ifdef InstallerFixture
  Result := Result + ' --fixture yes';
#endif
end;

function RunPayload(Mode: String): String;
var
  ExitCode: Integer;
  Detail: AnsiString;
  Args: String;
begin
  Result := '';
  { Avoid inherited Node preload paths reaching any machine-local installation. }
  SetEnvironmentVariable('NODE_OPTIONS', '');
  SetEnvironmentVariable('NODE_PATH', '');
  Args := PayloadArgs(Mode);
  if Mode = 'preflight' then
    Args := Args + ' --temp-root "' + ExpandConstant('{tmp}') + '"';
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

function WebView2Installed(): Boolean;
var
  Version: String;
begin
  Result := RegQueryStringValue(HKLM, WebView2Key, 'pv', Version) and (Version <> '');
  if not Result then
    Result := RegQueryStringValue(HKCU, WebView2Key, 'pv', Version) and (Version <> '');
end;

function EnsureWebView2(): Boolean;
var
  Installer, Detail: String;
  ResultCode: Integer;
begin
  Result := True;
  if WebView2Installed() then
  begin
    Log('WebView2 runtime already present; bundled installer not needed.');
    Exit;
  end;
  Installer := ExpandConstant('{app}\redist\WebView2\MicrosoftEdgeWebView2RuntimeInstallerX64.exe');
  if not FileExists(Installer) then
  begin
    Log('WebView2 runtime missing AND bundled offline installer missing: ' + Installer);
    Result := False;
    Exit;
  end;
  Log('Installing bundled offline WebView2 runtime: ' + Installer);
  if not Exec(Installer, '/silent /install', '', SW_SHOW, ewWaitUntilTerminated, ResultCode) then
  begin
    Detail := SysErrorMessage(ResultCode);
    Log('Bundled WebView2 installer could not start: ' + Detail);
    Result := False;
    Exit;
  end;
  Log('Bundled WebView2 installer exit code: ' + IntToStr(ResultCode));
  if WebView2Installed() then
    Log('WebView2 runtime installed from the package; no network was used.')
  else
  begin
    Log('WebView2 runtime still not registered after bundled install (exit ' + IntToStr(ResultCode) + ').');
    Result := False;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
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
    if not EnsureWebView2() then
    begin
      { Never fail the whole install for this: the runtime may still work per-user, and
        the bundled installer stays on disk for a manual retry without network. }
      if not WizardSilent then
        MsgBox('界面运行时（WebView2）未能自动安装。' + #13#10 +
          '可手动运行安装目录下的 redist\WebView2\MicrosoftEdgeWebView2RuntimeInstallerX64.exe，' + #13#10 +
          '全程不需要联网。', mbInformation, MB_OK);
    end;
#ifdef InstallerFixture
#ifdef InstallerFixtureFailure
    RaiseException('Synthetic post-publication failure for rollback regression');
#endif
#endif
  end;
  if CurStep = ssDone then
    SetupCompleted := True;
end;

procedure DeinitializeSetup();
var
  Failure: String;
begin
  if PayloadPublished and not SetupCompleted then
  begin
    { Inno registry/icon/file rollback finishes before this callback. Restore old tree.
      Fresh failed installations are saved beside the target, never silently destroyed. }
    Failure := RunPayload('abort');
    if Failure <> '' then
      Log('PAYLOAD ROLLBACK FAILED: ' + Failure)
    else
      Log('Payload rolled back; failed new tree retained with .saved- suffix.');
  end;
end;

function InitializeSetup(): Boolean;
var
  Answer: Integer;
begin
  Result := True;
  if not WebView2Installed() and not WizardSilent then
  begin
    Answer := MsgBox('未检测到 Microsoft Edge WebView2 运行时。' + #13#10 +
      '九日AI剪辑依赖它显示界面。安装包内已带微软官方离线运行时' + #13#10 +
      '（redist\WebView2，约 205 MB，安装时不联网），装完会自动装好。' + #13#10#13#10 +
      '是否继续安装？',
      mbConfirmation, MB_YESNO);
    Result := Answer = IDYES;
  end;
end;

function InitializeUninstall(): Boolean;
begin
  SetEnvironmentVariable('NODE_OPTIONS', '');
  SetEnvironmentVariable('NODE_PATH', '');
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and not UninstallSilent then
  begin
    // 明确告知：用户数据保留（静默卸载不弹窗，避免阻塞自动化）
    MsgBox('程序已卸载。' + #13#10 +
      '用户配置与任务记录保留在 %LOCALAPPDATA%\JiuriAIEdit，' + #13#10 +
      '素材与输出视频未被删除。', mbInformation, MB_OK);
  end;
end;
