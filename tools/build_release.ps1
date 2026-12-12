<#
.SYNOPSIS
  utinfo_vdr Windows 배포 빌드: Python 3.13 새 venv -> PyInstaller(onedir) -> 구성 검사 -> Inno Setup 설치 파일.

.DESCRIPTION
  이 스크립트는 "빌드"만 한다. 게시(gh release, releases/manifest.json 변경, git push)는
  하지 않는다 - 게시는 CLAUDE.md 규칙대로 사용자가 명시적으로 요청할 때 별도로 수행한다.

  결과물(모두 gitignore 대상):
    dist\utinfo_vdr\                       PyInstaller onedir 결과(utinfo_vdr.exe + _internal)
    dist\installer\utinfo_vdr-<ver>-setup.exe   설치 파일(4.0.0~ 자기업데이트의 windows.installer)
    dist\installer\utinfo_vdr-<ver>-win.zip     같은 빌드의 폴더형 zip(3.x 구버전용 브리지, windows.path)
    dist\installer\build_release-<ver>.log  빌드 로그(sys.version, 도구 버전, sha256 포함)
  -DevBuild이면 운영 폴더 대신 dist\installer-dev\ 에 utinfo_vdr-<ver>-dev-setup.exe,
  utinfo_vdr-<ver>-dev-win.zip, build_release-<ver>-dev.log로 만든다(운영 파일명과 겹치지 않음, 게시 금지).

  self_update.py의 MANIFEST_PUBLIC_KEY_B64가 아직 자리표시자(운영 공개키 미설정)이면 중단한다 -
  그 빌드를 게시하면 설치형 사용자가 자동 업데이트를 받지 못한다. 시험용 빌드만 -DevBuild로 허용.

.PARAMETER IsccPath
  ISCC.exe 경로. 생략하면 Inno Setup 6의 일반 설치 위치(사용자별/전체)를 찾는다.

.PARAMETER DevBuild
  운영 공개키가 없어도 빌드(시험용 - 게시 금지). 산출물은 dist\installer-dev\에 '-dev' 접미사로 나온다.

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_release.ps1
#>
[CmdletBinding()]
param(
    [string]$IsccPath = '',
    [switch]$DevBuild
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

# 배포 빌드는 Python 3.13으로 고정한다(설치 프로그램 전환 설계 확정 사항).
$PythonTag = '3.13'

$RepoRoot = Split-Path -Parent $PSScriptRoot
$SpecFile = Join-Path $RepoRoot 'qdrant_register_gui.spec'
$IssFile = Join-Path $RepoRoot 'installer\utinfo_vdr.iss'
$DistApp = Join-Path $RepoRoot 'dist\utinfo_vdr'
$VenvDir = Join-Path $RepoRoot 'build\venv-release'
# -DevBuild 산출물은 운영 산출물과 절대 섞이지 않게 별도 폴더(dist\installer-dev)에 '-dev' 접미사를 붙여
# 만든다(QA m5) - 운영 폴더 dist\installer의 같은 버전 파일을 덮어쓰거나 게시 때 잘못 집는 일을 막는다.
if ($DevBuild) {
    $OutDir = Join-Path $RepoRoot 'dist\installer-dev'
    $NameSuffix = '-dev'
} else {
    $OutDir = Join-Path $RepoRoot 'dist\installer'
    $NameSuffix = ''
}

# --- 버전 추출 (gui.py의 APP_VERSION) ---
$guiText = [System.IO.File]::ReadAllText((Join-Path $RepoRoot 'gui.py'), [System.Text.Encoding]::UTF8)
$m = [regex]::Match($guiText, '(?m)^APP_VERSION\s*=\s*"(\d+\.\d+\.\d+)"\s*$')
if (-not $m.Success) { throw 'gui.py에서 APP_VERSION = "x.y.z" 줄을 찾지 못했습니다.' }
$AppVer = $m.Groups[1].Value

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$LogFile = Join-Path $OutDir "build_release-$AppVer$NameSuffix.log"
# BOM을 먼저 써 둔다(PowerShell 5.1의 Add-Content -Encoding UTF8은 빈 파일에 BOM을 붙인다 - 첫 줄 앞에 섞이지 않게).
[System.IO.File]::WriteAllText($LogFile, '', (New-Object System.Text.UTF8Encoding($true)))

function Write-Log([string]$Message) {
    $line = '[{0}] {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
    Write-Host $line
    Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
}

# 외부 명령 실행: 출력은 화면과 로그에 남기고, 종료코드가 0이 아니면 중단한다.
# (PowerShell 5.1은 ErrorActionPreference=Stop에서 네이티브 명령의 stderr를 오류로 바꿔 버리므로
#  실행하는 동안만 Continue로 둔다 - PyInstaller/pip는 정상 진행 로그를 stderr로 찍는다.)
function Invoke-Native([string]$Exe, [string[]]$Arguments, [string]$What) {
    Write-Log ("실행: {0} {1}" -f $Exe, ($Arguments -join ' '))
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $Exe @Arguments 2>&1 | ForEach-Object {
            $text = "$_"
            Write-Host $text
            Add-Content -LiteralPath $LogFile -Value $text -Encoding UTF8
        }
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prev
    }
    if ($code -ne 0) { throw "$What 실패 (종료코드 $code). 로그: $LogFile" }
}

function Find-Iscc {
    if ($IsccPath) {
        if (-not (Test-Path -LiteralPath $IsccPath -PathType Leaf)) { throw "ISCC.exe가 없습니다: $IsccPath" }
        return $IsccPath
    }
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe')
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c -PathType Leaf)) { return $c }
    }
    throw 'Inno Setup 6(ISCC.exe)을 찾지 못했습니다. winget install JRSoftware.InnoSetup --scope user 로 설치하거나 -IsccPath로 지정하세요.'
}

Set-Location -LiteralPath $RepoRoot
Write-Log "utinfo_vdr 배포 빌드 시작: APP_VERSION=$AppVer, 저장소=$RepoRoot"

# --- manifest 서명 공개키 확인 (self_update.py MANIFEST_PUBLIC_KEY_B64 = 32바이트 ed25519 공개키 base64) ---
$suText = [System.IO.File]::ReadAllText((Join-Path $RepoRoot 'self_update.py'), [System.Text.Encoding]::UTF8)
$km = [regex]::Match($suText, '(?m)^MANIFEST_PUBLIC_KEY_B64\s*=\s*"([^"]*)"\s*$')
$keyOk = $false
if ($km.Success) {
    try { $keyOk = ([Convert]::FromBase64String($km.Groups[1].Value).Length -eq 32) } catch { $keyOk = $false }
}
if (-not $keyOk) {
    if ($DevBuild) {
        Write-Log '경고: 운영 공개키 미설정(MANIFEST_PUBLIC_KEY_B64) - -DevBuild 시험용 빌드. 이 결과물은 게시 금지.'
    } else {
        throw 'self_update.py의 MANIFEST_PUBLIC_KEY_B64가 운영 공개키가 아닙니다(tools\sign_manifest.py genkey 후 교체). 시험용이면 -DevBuild.'
    }
} else {
    Write-Log "manifest 서명 공개키: $($km.Groups[1].Value)"
}

$Iscc = Find-Iscc
Write-Log "ISCC: $Iscc"

# --- Python 3.13 확인 ---
$ErrorActionPreference = 'Continue'
$pyVersion = (& py "-$PythonTag" -c "import sys, struct; print(sys.version, '|', struct.calcsize('P') * 8, 'bit')" 2>&1 | Out-String).Trim()
$pyCode = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
if ($pyCode -ne 0) { throw "Python $PythonTag 을(를) 찾지 못했습니다(py -$PythonTag). 설치 후 다시 실행하세요: $pyVersion" }
Write-Log "빌드 Python(py -$PythonTag): $pyVersion"

# --- 새 venv ---
if (Test-Path -LiteralPath $VenvDir) {
    Write-Log "기존 빌드 venv 삭제: $VenvDir"
    Remove-Item -LiteralPath $VenvDir -Recurse -Force
}
Invoke-Native 'py' @("-$PythonTag", '-m', 'venv', $VenvDir) 'venv 생성'
$Py = Join-Path $VenvDir 'Scripts\python.exe'

$venvVersion = & $Py -c 'import sys; print(sys.version)'
Write-Log "venv sys.version: $venvVersion"
if (-not $venvVersion.StartsWith("$PythonTag.")) { throw "venv Python 버전이 $PythonTag 이(가) 아닙니다: $venvVersion" }

Invoke-Native $Py @('-m', 'pip', 'install', '--disable-pip-version-check', '-r', (Join-Path $RepoRoot 'requirements-build.txt')) '의존성 설치'
$pyiVersion = & $Py -m PyInstaller --version
Write-Log "PyInstaller: $pyiVersion"
& $Py -m pip freeze --disable-pip-version-check | ForEach-Object { Add-Content -LiteralPath $LogFile -Value "  pip freeze: $_" -Encoding UTF8 }

# --- PyInstaller ---
Invoke-Native $Py @('-m', 'PyInstaller', '--clean', '--noconfirm', $SpecFile) 'PyInstaller 빌드'

# --- dist 구성 검사: 루트에는 utinfo_vdr.exe와 _internal만 있어야 한다(config.json 등 유출 방지) ---
if (-not (Test-Path -LiteralPath (Join-Path $DistApp 'utinfo_vdr.exe') -PathType Leaf)) { throw "빌드 결과에 utinfo_vdr.exe가 없습니다: $DistApp" }
if (-not (Test-Path -LiteralPath (Join-Path $DistApp '_internal') -PathType Container)) { throw "빌드 결과에 _internal 폴더가 없습니다: $DistApp" }
$unexpected = @(Get-ChildItem -LiteralPath $DistApp -Force | Where-Object { $_.Name -notin @('utinfo_vdr.exe', '_internal') })
if ($unexpected.Count -gt 0) {
    throw ("dist\utinfo_vdr 루트에 허용되지 않은 항목이 있어 중단합니다(config.json 등 개인 설정 유출 방지): " + (($unexpected | ForEach-Object { $_.Name }) -join ', '))
}
Write-Log 'dist 구성 검사 통과: utinfo_vdr.exe + _internal'

# --- 4.2.0: 안내 창 그림·회사 CI가 번들에 들어갔는지 확인(저장소의 PNG 목록과 _internal 비교) ---
foreach ($res in @('help_images', 'assets')) {
    $srcPngs = @(Get-ChildItem -LiteralPath (Join-Path $RepoRoot $res) -Filter '*.png' -File | ForEach-Object { $_.Name })
    if ($srcPngs.Count -eq 0) { throw "저장소에 $res\*.png가 없습니다." }
    $missing = @($srcPngs | Where-Object { -not (Test-Path -LiteralPath (Join-Path $DistApp "_internal\$res\$_") -PathType Leaf) })
    if ($missing.Count -gt 0) { throw ("번들에 빠진 자원($res): " + ($missing -join ', ')) }
    Write-Log "번들 자원 확인: _internal\$res ($($srcPngs.Count)개)"
}

# --- Inno Setup 컴파일 ---
$setupName = "utinfo_vdr-$AppVer$NameSuffix-setup"
$setupExe = Join-Path $OutDir "$setupName.exe"
if (Test-Path -LiteralPath $setupExe) { Remove-Item -LiteralPath $setupExe -Force }
Invoke-Native $Iscc @('/Qp', "/DAppVer=$AppVer", "/DDistDir=$DistApp", "/O$OutDir", "/F$setupName", $IssFile) 'Inno Setup 컴파일'
if (-not (Test-Path -LiteralPath $setupExe -PathType Leaf)) { throw "설치 파일이 만들어지지 않았습니다: $setupExe" }

$hash = (Get-FileHash -LiteralPath $setupExe -Algorithm SHA256).Hash.ToLowerInvariant()
$size = (Get-Item -LiteralPath $setupExe).Length
Write-Log "설치 파일: $setupExe ($size bytes)"
Write-Log "sha256: $hash"

# --- 같은 빌드의 폴더형 zip (3.x 구버전 자기업데이트용 브리지, 압축 루트 = exe + _internal) ---
$zipPath = Join-Path $OutDir "utinfo_vdr-$AppVer$NameSuffix-win.zip"
if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
Invoke-Native $Py @((Join-Path $RepoRoot 'tools\make_release_zip.py'), $DistApp, $zipPath) '브리지 zip 생성'
$zipHash = (Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
Write-Log "브리지 zip: $zipPath ($((Get-Item -LiteralPath $zipPath).Length) bytes)"
Write-Log "브리지 zip sha256: $zipHash"
Write-Log '완료. 게시(gh release / manifest 서명 / push)는 이 스크립트가 하지 않습니다(CLAUDE.md 게시 절차 참고).'
