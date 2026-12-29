$ErrorActionPreference='Stop'
$root=(Resolve-Path "$PSScriptRoot\..\..").Path
Set-Location -LiteralPath $root
if ((git rev-parse HEAD) -ne $env:GITHUB_SHA) {throw 'source mismatch'}
if ($env:GITHUB_ACTIONS -ne 'true') {throw 'CI-only build'}
$version='0.4.0'
$work=Join-Path $env:RUNNER_TEMP 'kiwi-release-040'
if (Test-Path -LiteralPath $work) {throw 'scratch exists'}
New-Item -ItemType Directory -Path $work,"$work\wheels","$work\release" | Out-Null
function Fetch([string]$Url,[string]$Path,[string]$Hash) {
    & curl.exe -fL --retry 3 --silent --show-error $Url -o $Path
    if ($LASTEXITCODE -ne 0 -or (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -ne $Hash) {throw "Download verification failed: $Path"}
}
Fetch 'https://github.com/KTL-deep/Kiwi/releases/download/v0.3.0/Kiwi-Setup-0.3.0.exe' "$work\previous-setup.exe" '08a15437b3f86e6f965db637b92a0a58ae95c5d5ef27636e7206d12bde194cb5'
Fetch 'https://ziglang.org/download/0.13.0/zig-windows-x86_64-0.13.0.zip' "$work\zig.zip" 'd859994725ef9402381e557c60bb57497215682e355204d754ee3df75ee3c158'
Expand-Archive -LiteralPath "$work\zig.zip" -DestinationPath "$work\tool"
$zig="$work\tool\zig-windows-x86_64-0.13.0\zig.exe"
if ((& $zig version) -ne '0.13.0') {throw 'Zig mismatch'}
Fetch 'https://downloads.sourceforge.net/project/nsis/NSIS%203/3.11/nsis-3.11-setup.exe' "$work\nsis.exe" '38d49f8fe09b1c332b01d0940e57b7258f4447733643273a01c59959ad9d3b0a'
$seven='C:\Program Files\7-Zip\7z.exe'
& $seven x "$work\nsis.exe" "-o$work\nsis" -y | Out-Null
if ($LASTEXITCODE) {throw 'NSIS extraction'}
$make="$work\nsis\makensis.exe"
if ((& $make /VERSION) -notmatch '^v3\.11') {throw 'NSIS version'}
Fetch 'https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip' "$work\python.zip" '009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b'
python -c 'import sys; assert sys.version_info[:3]==(3,11,9)'
if ($LASTEXITCODE) {throw 'Python version'}
python -m pip download --index-url https://pypi.org/simple --require-hashes --no-deps --only-binary=:all: --implementation cp --python-version 311 --abi cp311 --platform win_amd64 -d "$work\wheels" -r requirements-win-lock.txt
if ($LASTEXITCODE) {throw 'wheel lock'}
$env:ZIG_GLOBAL_CACHE_DIR="$work\zig-global-cache"
$env:ZIG_LOCAL_CACHE_DIR="$work\zig-local-cache"
& $zig cc -target x86_64-windows-gnu -O2 -shared loop.c -lole32 -luuid -o "$work\loop.dll"
if ($LASTEXITCODE) {throw 'loop compile'}
& $zig cc -target x86_64-windows-gnu -O2 launch.c kiwi.rc -o "$work\Kiwi.exe"
if ($LASTEXITCODE) {throw 'launch compile'}
python pack.py --workdir $work --release-dir "$work\release" --version $version
if ($LASTEXITCODE) {throw 'package'}
& $make /V2 "/DBUILD_DIST_PATTERN=$work\dist\*" "/DRELEASE_DIR=$work\release" "/DKIWI_VERSION=$version" setup.nsi
if ($LASTEXITCODE) {throw 'NSIS compile'}
git -c core.autocrlf=false archive --format=zip --prefix="Kiwi-$version/" --output="$work\release\Kiwi-Source-$version.zip" HEAD
if ($LASTEXITCODE) {throw 'source archive'}
$lines=Get-ChildItem "$work\release" -File | Sort-Object Name | ForEach-Object {"$((Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant())  $($_.Name)"}
[IO.File]::WriteAllText("$work\release\SHA256SUMS.txt",($lines -join "`n")+"`n",[Text.Encoding]::ASCII)
