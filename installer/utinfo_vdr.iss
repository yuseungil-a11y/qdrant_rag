; utinfo_vdr(유티정보 AI Vector 등록 프로그램, 4.2.0 이전 표시 이름: 유티정보 벡터 등록 프로그램) Windows 설치 프로그램 - Inno Setup 6 스크립트.
;
; 빌드는 직접 ISCC를 돌리지 말고 tools\build_release.ps1을 쓸 것(Python 3.13 새 venv에서
; PyInstaller 빌드 -> dist\utinfo_vdr 구성 검사 -> 이 스크립트 컴파일 -> sha256 출력).
; 직접 컴파일할 때는 두 값을 반드시 넘긴다:
;   ISCC /DAppVer=3.4.2 /DDistDir=D:\...\dist\utinfo_vdr installer\utinfo_vdr.iss
;
; 설계 원칙(1단계, 2026-12-10 확정):
;   - 사용자별 설치(관리자 권한 요청 없음). 기본 경로 {autopf}\utinfo_vdr = %LOCALAPPDATA%\Programs\utinfo_vdr.
;   - 설치 파일에는 utinfo_vdr.exe와 _internal\* 만 넣는다(허용목록). config.json 등 사용자 파일은
;     절대 넣지 않는다 - dist 폴더 전체를 와일드카드로 담지 말 것.
;   - 업그레이드 때는 {app}\_internal만 지우고 다시 깐다. 설치 폴더의 config.json, app.log,
;     incoming 등 사용자 파일은 건드리지 않는다.
;   - 제거 때 설정·데이터 삭제 여부를 묻는다(기본 "아니오", 무인 제거는 항상 보존).
;   - 실행 중인 앱은 앱이 만드는 이름 있는 뮤텍스(gui.py _acquire_single_instance_lock)로 감지한다.
;
; 실측 결과(Inno Setup 6.7.3, 2026-12-10) - 2단계(앱의 자기업데이트가 이 설치 파일을 실행) 설계 시 참고:
;   - InitializeSetup이 AppMutex 검사보다 먼저 실행된다. 그래서 InitializeSetup의 뮤텍스 대기가
;     유효하다. 대기 후에도 뮤텍스가 있으면 /SILENT /SUPPRESSMSGBOXES에서 AppMutex 안내창은
;     "취소"로 처리되어 종료코드 1로 끝난다(아무 파일도 바꾸지 않음, DeinitializeSetup은 호출됨).
;   - /DIR 값은 반드시 따옴표로 감쌀 것: /DIR="C:\공백 경로" 와 "/DIR=C:\공백 경로"(Python
;     subprocess 리스트 인자 방식) 모두 정상, 끝 역슬래시도 정상. 따옴표 없이 공백이 있으면
;     공백 앞에서 잘려 엉뚱한 폴더에 설치된다.
;   - 설치 도중 파일이 사용 중이면 /SUPPRESSMSGBOXES의 기본 응답은 Abort -> 종료코드 5.
;     롤백은 "이번에 새로 깐 파일 삭제"뿐이고 [InstallDelete]로 이미 지운 _internal은 되살리지
;     않는다(앱이 깨진 상태로 남음). /NOCLOSEAPPLICATIONS를 쓰지 않으면 무인 모드에서도
;     Restart Manager가 파일을 잡은 프로세스를 (강제 아님) 종료시켜 이 상황을 대부분 피한다.
;   - Restart Manager 종료 요청에 앱(tkinter)은 약 0.4초 만에 정상 종료한다(app.log "정상 종료").

#ifndef AppVer
  #error AppVer가 정의되지 않았습니다. /DAppVer=x.y.z 로 넘기세요(tools\build_release.ps1 사용 권장).
#endif
#ifndef DistDir
  #error DistDir가 정의되지 않았습니다. /DDistDir=<dist\utinfo_vdr 폴더> 로 넘기세요(tools\build_release.ps1 사용 권장).
#endif

; 4.2.0: 표시 이름만 변경(시작 메뉴·바탕화면 바로가기·제거 목록·마법사 제목). AppId·설치 폴더·exe 이름·뮤텍스는 그대로.
#define AppName "유티정보 AI Vector 등록 프로그램"
; 4.2.0 이전 표시 이름 - 업그레이드할 때 이 이름으로 만들어 둔 바로가기를 정리한다(우리 exe를 가리킬 때만, [Code] 참고).
#define OldAppName "유티정보 벡터 등록 프로그램"
#define AppExe "utinfo_vdr.exe"
; gui.py의 CreateMutexW 이름과 정확히 같아야 한다(대소문자 구분).
#define AppMutexName "UtinfoVDR_SingleInstance_Mutex"
; 설치 프로그램 내부 식별자. 이 값은 절대 바꾸지 말 것 - 바꾸면 기존 설치를 같은 프로그램으로
; 인식하지 못해 업그레이드가 아니라 별도 설치가 되고(제거 항목 중복, 이전 설치 폴더 재사용 실패),
; 아래 [Code]의 레지스트리 조회도 깨진다.
#define AppIdGuid "C1E4C755-BD40-45F8-922D-DE7B7D69128D"

[Setup]
; 변경 금지(위 AppIdGuid 설명 참고). 앞의 "{{"는 Inno Setup의 중괄호 이스케이프다.
AppId={{{#AppIdGuid}}
AppName={#AppName}
AppVersion={#AppVer}
AppVerName={#AppName} {#AppVer}
AppPublisher=유티정보(주)
VersionInfoVersion={#AppVer}
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} 설치 프로그램

; --- 사용자별 설치 (관리자 권한 요청 없음, 설치 모드 전환 허용 안 함) ---
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

; --- 설치 경로 ---
; PrivilegesRequired=lowest이면 {autopf}는 %LOCALAPPDATA%\Programs가 된다.
DefaultDirName={autopf}\utinfo_vdr
; 최초 설치 때만 경로 선택 화면을 보이고, 업그레이드는 이전 설치 폴더를 그대로 쓴다.
UsePreviousAppDir=yes
DisableDirPage=auto
AllowRootDirectory=no
AllowUNCPath=no
AllowNetworkDrive=no
; 시작 메뉴는 폴더 없이 바로가기 하나만 만든다.
DisableProgramGroupPage=yes
DefaultGroupName={#AppName}

; --- 실행 중인 앱 처리 ---
AppMutex={#AppMutexName}
; 뮤텍스 검사·대기가 1차 수단이고, Restart Manager 종료 요청은 대비책이다.
; 강제 종료(force, /FORCECLOSEAPPLICATIONS)는 쓰지 않는다 - 등록 작업 중인 데이터를 잃을 수 있음.
CloseApplications=yes
; 앱이 RegisterApplicationRestart를 쓰지 않으므로 Restart Manager 재시작은 동작하지 않는다.
; 재실행은 아래 [Run]이 /RELAUNCH=1일 때만 맡는다(중복 실행 방지).
RestartApplications=no

; --- 출력 ---
OutputDir=..\dist\installer
OutputBaseFilename=utinfo_vdr-{#AppVer}-setup
SetupIconFile=..\icon.ico
Compression=lzma2/max
SolidCompression=yes
SetupLogging=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[CustomMessages]
korean.KeepSettingsHint=기존에 쓰던 폴더를 선택하면 설정이 유지됩니다.
korean.BadDirProgramFiles=Program Files, Windows 시스템 폴더, 네트워크 경로, 드라이브 루트, 너무 긴 경로(150자 초과)에는 설치할 수 없습니다.%n다른 폴더를 선택하세요(기본값 권장).%n%n선택한 폴더: %1
korean.AskDeleteUserData=설정과 데이터도 함께 삭제할까요?%n%n삭제 대상(설치 폴더 안):%n  config.json(서버 주소·인증키·위키 계정), 설정 백업, app.log,%n  concept_queue.json(온톨로지 사용 대기열), incoming, extracted_images, extracted_text, _update 폴더%n%n"아니오"를 누르면 그대로 남겨 두며, 나중에 다시 설치할 때 같은 폴더를 고르면 설정이 유지됩니다.%n%n폴더: %1
korean.RelaunchFailed=업데이트 설치를 완료하지 못했고, 기존 프로그램을 다시 실행할 수 없는 상태입니다.%n%n아래 설치 파일을 다시 실행해 주세요(설정은 유지됩니다).%n설치 파일: %2%n설치 로그: %1

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; 업그레이드 시 이전 버전의 라이브러리가 섞이지 않도록 _internal만 통째로 지운다.
; 설치 폴더의 다른 항목(config.json 등)은 절대 지우지 않는다. 우리 앱이 실제로 깔려 있는
; 폴더일 때만 지운다(사용자가 엉뚱한 폴더를 골랐을 때 남의 _internal을 지우지 않도록).
Type: filesandordirs; Name: "{app}\_internal"; Check: IsExistingAppDir

[Files]
; 허용목록: exe 본체와 _internal 하위만. "{#DistDir}\*" 같은 와일드카드는 금지(config.json 유출 방지).
Source: "{#DistDir}\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#DistDir}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
; 앱의 자기업데이트가 /RELAUNCH=1로 호출했을 때만 설치 후 자동 재실행(무인 포함).
Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Flags: nowait; Check: IsRelaunchRequested
; 일반 대화형 설치는 마침 화면의 "실행" 체크박스로만 실행(무인 설치는 실행 안 함).
Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,{#StringChange(AppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent; Check: not IsRelaunchRequested

[Code]
const
  AppMutexName = '{#AppMutexName}';
  AppExeName = '{#AppExe}';
  UninstallRegKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{{#AppIdGuid}}_is1';
  MutexWaitStepMs = 500;
  MutexWaitMaxSteps = 120;  { 500ms x 120 = 최대 60초 }
  { _internal 아래 가장 긴 상대경로가 101자(3.4.2, lxml xsl 파일 - 2026-12-10 실측)라서
    설치 폴더가 약 157자를 넘으면 MAX_PATH(260)를 넘는 파일이 생긴다. 의존성 증가 여유를 두고 150자로 제한. }
  MaxAppDirLen = 150;

var
  InstallStarted: Boolean;
  InstallSucceeded: Boolean;

function IsRelaunchRequested(): Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;

{ Dir이 Parent와 같거나 그 하위이면 True. 둘 다 정규화된 전체 경로여야 한다. }
function IsSameOrUnder(const Dir, Parent: String): Boolean;
var
  D, P: String;
begin
  Result := False;
  if Parent = '' then
    Exit;
  D := Lowercase(AddBackslash(Dir));
  P := Lowercase(AddBackslash(Parent));
  Result := Copy(D, 1, Length(P)) = P;
end;

function TryExpand(const C: String): String;
begin
  try
    Result := ExpandConstant(C);
  except
    Result := '';
  end;
end;

{ 8.3 짧은 이름(예: C:\PROGRA~1) 방어(QA m2): kernel32 GetLongPathNameW로 긴 이름으로 바꾼 뒤 비교한다.
  GetLongPathNameW는 실제로 있는 경로만 바꿀 수 있으므로(새 설치 폴더는 아직 없음), 있는 가장 깊은 상위
  폴더까지만 긴 이름으로 바꾸고 나머지(아직 없는 하위 경로 - 없는 이름은 무엇의 짧은 이름도 아님)는 그대로
  붙인다. 실패하면 원래 문자열을 그대로 쓴다(최선 노력). 한계: 접합점(junction)/심볼릭 링크/subst
  드라이브로 금지 폴더를 다른 이름으로 가리키는 경우는 여기서 풀지 않는다(앱 쪽 Python 사전점검은
  Path.resolve()로 실제 경로를 쓰고, 사용자별 설치(lowest)라 Program Files/Windows에는 어차피 쓰기
  권한이 없어 설치가 실패한다). }
function GetLongPathNameW(lpszShortPath: String; lpszLongPath: String; cchBuffer: Cardinal): Cardinal;
  external 'GetLongPathNameW@kernel32.dll stdcall';

function ToLongPath(const Path: String): String;
var
  Head, Tail, Parent, Buf: String;
  N: Cardinal;
begin
  Result := Path;
  Head := RemoveBackslashUnlessRoot(Path);
  Tail := '';
  while (Head <> '') and (not DirExists(Head)) and (not FileExists(Head)) do
  begin
    Parent := ExtractFileDir(Head);
    if (Parent = '') or (Parent = Head) then
      Exit;
    Tail := AddBackslash(ExtractFileName(Head)) + Tail;
    Head := Parent;
  end;
  if Head = '' then
    Exit;
  SetLength(Buf, 1024);
  N := GetLongPathNameW(Head, Buf, 1024);
  if (N = 0) or (N >= 1024) then
  begin
    Log('긴 이름 변환 실패(원래 경로로 검사): ' + Path);
    Exit;
  end;
  Result := RemoveBackslashUnlessRoot(AddBackslash(Copy(Buf, 1, N)) + Tail);
  if CompareText(Result, RemoveBackslashUnlessRoot(Path)) <> 0 then
    Log('긴 이름으로 변환: ' + Path + ' -> ' + Result);
end;

{ 설치하면 안 되는 경로면 True: UNC, 드라이브 루트, 너무 긴 경로, Program Files, Windows, System 폴더. }
function IsForbiddenDir(const RawDir: String): Boolean;
var
  Dir: String;
begin
  Dir := ToLongPath(RemoveBackslashUnlessRoot(ExpandFileName(RawDir)));
  Result := (Copy(Dir, 1, 2) = '\\') or (Length(RemoveBackslash(Dir)) <= 2)
    or (Length(Dir) > MaxAppDirLen)
    or IsSameOrUnder(Dir, TryExpand('{commonpf32}'))
    or IsSameOrUnder(Dir, TryExpand('{win}'))
    or IsSameOrUnder(Dir, TryExpand('{sys}'));
  if (not Result) and IsWin64 then
    Result := IsSameOrUnder(Dir, TryExpand('{commonpf64}'))
      or IsSameOrUnder(Dir, TryExpand('{syswow64}'));
  if Result then
    Log('설치 금지 경로로 판정: ' + Dir);
end;

{ [InstallDelete]용: 선택한 폴더에 이 앱이 실제로 깔려 있을 때만 _internal을 지운다. }
function IsExistingAppDir(): Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\' + AppExeName));
  Log('기존 설치 폴더 여부(_internal 삭제 대상): ' + IntToStr(Ord(Result)));
end;

function InitializeSetup(): Boolean;
var
  I: Integer;
begin
  Result := True;
  InstallStarted := False;
  InstallSucceeded := False;
  Log('RELAUNCH=' + ExpandConstant('{param:RELAUNCH|0}') + ', silent=' + IntToStr(Ord(WizardSilent)));
  { 앱의 자기업데이트가 설치 프로그램을 띄운 직후에는 앱이 아직 종료 중일 수 있다.
    무인/재실행 요청일 때만 최대 60초 기다린다(대화형 단독 실행은 기다리지 않고 바로
    AppMutex 안내를 보여 주는 편이 낫다 - 창 없이 60초 멈춘 것처럼 보이지 않도록). }
  if WizardSilent or IsRelaunchRequested then
  begin
    I := 0;
    while CheckForMutexes(AppMutexName) and (I < MutexWaitMaxSteps) do
    begin
      Sleep(MutexWaitStepMs);
      I := I + 1;
    end;
    Log('뮤텍스 대기 ' + IntToStr(I * MutexWaitStepMs) + 'ms, 아직 실행 중=' + IntToStr(Ord(CheckForMutexes(AppMutexName))));
  end;
end;

procedure InitializeWizard();
begin
  WizardForm.SelectDirBrowseLabel.Caption :=
    WizardForm.SelectDirBrowseLabel.Caption + #13#10 + CustomMessage('KeepSettingsHint');
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = wpSelectDir) and IsForbiddenDir(WizardDirValue) then
  begin
    SuppressibleMsgBox(FmtMessage(CustomMessage('BadDirProgramFiles'), [WizardDirValue]), mbError, MB_OK, IDOK);
    Result := False;
  end;
end;

{ 경로 선택 화면이 생략되는 경우(업그레이드, /DIR= 무인 설치)까지 막는 최종 검사. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if IsForbiddenDir(WizardDirValue) then
    Result := FmtMessage(CustomMessage('BadDirProgramFiles'), [WizardDirValue]);
end;

{ 4.2.0: 표시 이름 변경 후 업그레이드하면 이전 이름의 바로가기가 새 이름 바로가기와 함께 남는다.
  이전 이름 바로가기 중 대상이 이 설치 폴더의 exe인 것만 지운다(다른 프로그램이나 사용자가 만든 같은 이름
  바로가기는 건드리지 않음). 대상 확인(WScript.Shell)이 실패하면 지우지 않는다. }
procedure RemoveOldNameShortcut(const LinkPath: String);
var
  Shell, Link: Variant;
  Target, Expected: String;
begin
  if not FileExists(LinkPath) then
    Exit;
  Expected := ExpandConstant('{app}\' + AppExeName);
  try
    Shell := CreateOleObject('WScript.Shell');
    Link := Shell.CreateShortcut(LinkPath);
    Target := Link.TargetPath;
  except
    Log('이전 이름 바로가기 대상 확인 실패(그대로 둠): ' + LinkPath);
    Exit;
  end;
  if CompareText(ToLongPath(Target), ToLongPath(Expected)) = 0 then
  begin
    if DeleteFile(LinkPath) then
      Log('이전 이름 바로가기 삭제: ' + LinkPath)
    else
      Log('이전 이름 바로가기 삭제 실패: ' + LinkPath);
  end
  else
    Log('이전 이름 바로가기의 대상이 이 설치가 아니어서 그대로 둠: ' + LinkPath);
end;

procedure RemoveOldNameShortcuts();
begin
  RemoveOldNameShortcut(TryExpand('{autoprograms}\{#OldAppName}.lnk'));
  RemoveOldNameShortcut(TryExpand('{autodesktop}\{#OldAppName}.lnk'));
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
    InstallStarted := True
  else if CurStep = ssPostInstall then
  begin
    InstallSucceeded := True;
    RemoveOldNameShortcuts();
  end;
end;

// 설치 대상 폴더: app 상수가 아직 정해지지 않았으면(초기화 단계 실패 - 예: 뮤텍스 대기 후 AppMutex 취소)
// 자기업데이트가 넘긴 /DIR= 값을 쓰고(QA m4 - 폴더형 전환은 이전 설치 기록이 없다), 그것도 없으면 이전 설치 기록에서 찾는다.
function GetTargetDir(): String;
begin
  Result := TryExpand('{app}');
  if Result = '' then
    Result := Trim(TryExpand('{param:DIR|}'));
  if Result = '' then
    if not RegQueryStringValue(HKCU, UninstallRegKey, 'Inno Setup: App Path', Result) then
      Result := '';
end;

procedure DeinitializeSetup();
var
  Dir: String;
  Code: Integer;
begin
  if InstallSucceeded or not IsRelaunchRequested then
    Exit;
  { 자기업데이트로 호출됐는데 설치가 끝나지 못한 경우: 앱이 사라진 채로 두지 않는다. }
  if CheckForMutexes(AppMutexName) then
  begin
    Log('설치 실패, 앱이 아직 실행 중이므로 재실행하지 않음');
    Exit;
  end;
  Dir := GetTargetDir();
  if (not InstallStarted) and (Dir <> '') and FileExists(AddBackslash(Dir) + AppExeName)
     and DirExists(AddBackslash(Dir) + '_internal') then
  begin
    Log('설치 실패(파일 변경 전), 기존 앱 재실행: ' + Dir);
    Exec(AddBackslash(Dir) + AppExeName, '', Dir, SW_SHOWNORMAL, ewNoWait, Code);
  end
  else if (not InstallStarted) and (Dir = '') then
  begin
    // 파일을 하나도 바꾸지 않았고 대상 폴더도 알 수 없음(app 상수, /DIR, 설치 기록 모두 없음) - 앱이 깨졌다고
    // 단정할 근거가 없으므로 "기존 앱이 깨졌다" 안내창을 띄우지 않는다(QA m4).
    Log('설치 실패(파일 변경 전), 대상 폴더를 알 수 없어 재실행·안내 생략');
  end
  else
  begin
    Log('설치 실패, 기존 앱이 온전하지 않을 수 있어 안내 표시. dir=' + Dir + ', started=' + IntToStr(Ord(InstallStarted)));
    { 무인 모드에서도 보이도록 일부러 SuppressibleMsgBox가 아닌 MsgBox를 쓴다. }
    { 앱의 자기업데이트는 설치 파일을 <설치폴더>\_update\에 받아 실행하고, 실패하면 지우지 않고 보존한다. }
    MsgBox(FmtMessage(CustomMessage('RelaunchFailed'), [TryExpand('{log}'), TryExpand('{srcexe}')]), mbError, MB_OK);
  end;
end;

{ ---------------- 제거 ---------------- }

procedure DeleteIfExists(const Path: String);
begin
  if FileExists(Path) then
    if not DeleteFile(Path) then
      Log('삭제 실패: ' + Path);
end;

procedure DelTreeIfExists(const Path: String);
begin
  if DirExists(Path) then
    if not DelTree(Path, True, True, True) then
      Log('폴더 삭제 실패: ' + Path);
end;

{ 알려진 이름만 지운다 - 설치 폴더 안의 다른 파일(사용자가 직접 넣은 것)은 건드리지 않는다. }
procedure DeleteUserData(const Dir: String);
var
  FindRec: TFindRec;
  Base: String;
begin
  Base := AddBackslash(Dir);
  DeleteIfExists(Base + 'config.json');
  DeleteIfExists(Base + 'config.json.tmp');
  DeleteIfExists(Base + 'app.log');
  DeleteIfExists(Base + 'app.log.1');
  DeleteIfExists(Base + 'app.log.2');
  { 4.8.0: 온톨로지 사용 재전송 대기열(문서 경로·개념 이름) }
  DeleteIfExists(Base + 'concept_queue.json');
  DeleteIfExists(Base + 'concept_queue.json.tmp');
  if FindFirst(Base + 'config.json.bak-*', FindRec) then
  begin
    try
      repeat
        if FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY = 0 then
          DeleteIfExists(Base + FindRec.Name);
      until not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
  DelTreeIfExists(Base + 'incoming');
  DelTreeIfExists(Base + 'extracted_images');
  DelTreeIfExists(Base + 'extracted_text');
  DelTreeIfExists(Base + '_update');
  { 비어 있을 때만 지워진다(남은 파일이 있으면 폴더 유지). }
  RemoveDir(Dir);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Dir: String;
begin
  if CurUninstallStep <> usPostUninstall then
    Exit;
  Dir := ExpandConstant('{app}');
  { 무인 제거는 항상 보존. 대화형은 묻고 기본값은 "아니오". }
  if UninstallSilent then
  begin
    Log('무인 제거: 설정·데이터 보존');
    Exit;
  end;
  if MsgBox(FmtMessage(CustomMessage('AskDeleteUserData'), [Dir]), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
  begin
    Log('사용자 선택: 설정·데이터 삭제');
    DeleteUserData(Dir);
  end
  else
    Log('사용자 선택: 설정·데이터 보존');
end;
