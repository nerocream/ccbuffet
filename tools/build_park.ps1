#Requires -Version 7.0
[CmdletBinding()]
param(
    [ValidateSet('arm64-v8a','x86_64')][string]$Abi = 'arm64-v8a',
    [ValidateRange(0,99)][int]$BuildNumber = 9,
    [switch]$DebugApk,
    [switch]$Offline,
    [switch]$RebuildPark,
    [switch]$Sign,
    [string]$UpdateIndex,
    [string]$Python,
    [string]$Gradle
)
$ErrorActionPreference = 'Stop'
if (!$DebugApk -and $Abi -ne 'arm64-v8a') { throw 'Only arm64-v8a is distributed' }
if ($Sign -and $DebugApk) { throw 'Debug signing is handled by Gradle' }
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
if (!$env:ANDROID_HOME) { $env:ANDROID_HOME = Join-Path $env:USERPROFILE 'AppData\Local\Android\Sdk' }
$env:ANDROID_SDK_ROOT = $env:ANDROID_HOME
if (!$env:JAVA_HOME) { $env:JAVA_HOME = Join-Path $env:ProgramFiles 'Android\Android Studio\jbr' }
$env:GRADLE_USER_HOME = Join-Path $root '.tools/android/gradle-home'
$env:ANDROID_USER_HOME = Join-Path $root '.tools/android/android-user'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:OPENAI_API_KEY = ''
$env:Path = "$env:JAVA_HOME\bin;$env:ANDROID_HOME\platform-tools;$env:Path"
if (!$Python) {
    foreach ($candidate in '.venv/Scripts/python.exe','../.venv/Scripts/python.exe') {
        if (Test-Path -LiteralPath $candidate) { $Python = (Resolve-Path -LiteralPath $candidate).Path; break }
    }
    if (!$Python) { $Python = (Get-Command python.exe -CommandType Application).Source }
}
if (!$env:CC_BUILD_PYTHON) {
    foreach ($location in '.tools/python','../.tools/python') {
        $candidate = Join-Path $location 'cpython-3.13-windows-x86_64-none/python.exe'
        if (Test-Path -LiteralPath $candidate) { $env:CC_BUILD_PYTHON=(Resolve-Path -LiteralPath $candidate).Path; break }
    }
    if (!$env:CC_BUILD_PYTHON) { $env:CC_BUILD_PYTHON=$Python }
}
if (!$Gradle) {
    foreach ($candidate in '.tools/android/gradle-9.1.0/bin/gradle.bat','../.tools/android/gradle-9.1.0/bin/gradle.bat','android/gradlew.bat') {
        if (Test-Path -LiteralPath $candidate) { $Gradle=(Resolve-Path -LiteralPath $candidate).Path; break }
    }
}
function Invoke-ParkBuildPython {
    param([string]$Module, [string[]]$Params=@())
    & $Python -B -X utf8 -m $Module @Params
    if ($LASTEXITCODE) { throw "Build failed in $Module" }
}
& $env:CC_BUILD_PYTHON -B -c 'import sys;sys.exit(0 if sys.version_info[:2]==(3,13) else 1)'
if ($LASTEXITCODE) { throw 'CC_BUILD_PYTHON must be set to a Python 3.13 executable' }
Invoke-ParkBuildPython tools.android_core
if (!(Test-Path -LiteralPath '.tools/android/kit/assets/runtime/manifest.json')) {
    if ($Offline) { throw 'Missing Android inputs. Run python -B -m tools.prepare_android --archive <source.zip> first.' }
    Invoke-ParkBuildPython tools.prepare_android
}
if ($RebuildPark) {
    if (!$env:ANDROID_NDK_HOME) { $env:ANDROID_NDK_HOME = Join-Path $env:ANDROID_HOME 'ndk/28.2.13676358' }
    if (!$env:LIBCLANG_PATH) { $env:LIBCLANG_PATH = Join-Path $root '.tools/native-deps' }
    if (Test-Path -LiteralPath '.tools/cargo/bin/cargo.exe') {
        $env:CARGO_HOME=Join-Path $root '.tools/cargo'
        $env:RUSTUP_HOME=Join-Path $root '.tools/rustup'
        $env:Path="$env:CARGO_HOME\bin;$env:Path"
    }
    $env:CARGO_NET_OFFLINE = if ($Offline) { 'true' } else { 'false' }
    $env:CARGO_PROFILE_RELEASE_DEBUG = '0'
    New-Item -ItemType Directory -Force -Path .tools/js | Out-Null
    Copy-Item -LiteralPath tools/park-js/package.json,tools/park-js/package-lock.json -Destination .tools/js
    $npmArgs = @('ci','--prefix','.tools/js','--no-audit','--no-fund')
    if ($Offline) { $npmArgs += '--offline' }
    & npm.cmd @npmArgs
    if ($LASTEXITCODE) { throw 'Unable to prepare the source runtime polyfills' }
    Invoke-ParkBuildPython tools.park_assets
    Invoke-ParkBuildPython tools.park_native
}
foreach ($check in @('.tools/android/kit/assets/runtime/manifest.json','.tools/park-kit/assets.sha256.json',
                     ".tools/park-kit/jniLibs/$Abi/libpark_ffi.so",'.tools/native-deps/jna-5.18.1.aar')) {
    if (!(Test-Path -LiteralPath $check)) { throw "Missing $check. Run python -B -m tools.prepare_android or see BUILD-PARK.md." }
}
Invoke-ParkBuildPython tools.park_native_paths @('--prepare','--abi',$Abi)
$env:TEMP = Join-Path $root '.tools/gradle-tmp'
$env:TMP = $env:TEMP
New-Item -ItemType Directory -Force -Path $env:TEMP,$env:ANDROID_USER_HOME | Out-Null
$gradleArgs = @('-p','android','--console=plain',"-PccAbi=$Abi","-PccBuild=$BuildNumber")
if ($UpdateIndex) {
    $url = $null
    if (![Uri]::TryCreate($UpdateIndex, [UriKind]::Absolute, [ref]$url) -or
            $url.Scheme -ne 'https' -or !$url.Host -or $url.UserInfo -or $url.Query -or $url.Fragment -or
            $UpdateIndex -cnotmatch '^https://[a-zA-Z0-9._:-]+/[a-zA-Z0-9_~./-]+$') {
        throw 'Use a stable, public HTTPS update manifest URL without credentials or query parameters.'
    }
}
if ($PSBoundParameters.ContainsKey('UpdateIndex')) {
    $gradleArgs += "-PccUpdateIndex=$UpdateIndex"
}
if ($Offline) { $gradleArgs += '--offline' }
if ($DebugApk) {
    $gradleArgs += ':app:assembleDebug'
    if (Test-Path -LiteralPath 'android/app/src/androidTest' -PathType Container) {
        $gradleArgs += ':app:assembleDebugAndroidTest'
    }
}
else { $gradleArgs += @(':app:lintRelease',':app:assembleRelease') }
& $Gradle @gradleArgs
if ($LASTEXITCODE) { throw 'APK build failed' }
if ($DebugApk) {
    Invoke-ParkBuildPython tools.android_check @('android/app/build/outputs/apk/debug/app-debug.apk','--abi',$Abi,'--debug')
} elseif ($Sign) {
    Invoke-ParkBuildPython tools.android_release @('--stage-only')
} else {
    & $Python -B -c 'from tools.android_check import inspect;from tools.android_release import UNSIGNED;print(inspect(UNSIGNED,signed=False))'
    if ($LASTEXITCODE) { throw 'Unsigned APK audit failed' }
}
