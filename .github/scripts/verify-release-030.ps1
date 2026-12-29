param([Parameter(Mandatory)][string]$Work,[Parameter(Mandatory)][string]$Commit)
$ErrorActionPreference='Stop'
$root=(Resolve-Path "$PSScriptRoot\..\..").Path
Set-Location -LiteralPath $root
$work=(Resolve-Path -LiteralPath $Work).Path
$version='0.3.0'
$release="$work\release"
$portable="$work\verify-portable"
$setup="$work\verify-setup"
if ((Test-Path -LiteralPath $portable) -or (Test-Path -LiteralPath $setup)) {throw 'Verify scratch already exists'}
& 'C:\Program Files\7-Zip\7z.exe' x "$release\Kiwi-Setup-$version.exe" "-o$setup" -y | Out-Null
if ($LASTEXITCODE) {throw 'installer extract'}
python .github/scripts/verify-release-030.py $work $Commit
if ($LASTEXITCODE) {throw 'archive verification'}
$env:KIWI_DATA="$work\test-profile"
$env:QT_QPA_PLATFORM='windows'
$env:KIWI_TEST_RUNTIME="$portable\Kiwi\runtime"
$env:KIWI_TEST_REPO=$root
$test=Get-Content -LiteralPath .github/scripts/run-release-test.py -Raw
foreach ($scale in '1','1.25','1.5','2') {
 $env:QT_SCALE_FACTOR=$scale
 $modules=if($scale -eq '1'){@(git ls-files 'test_*.py' | ForEach-Object {[IO.Path]::GetFileNameWithoutExtension($_)})}else{@('test_ui_timeline','test_ui_controls','test_review_ui')}
 if ($scale -eq '1' -and $modules.Count -lt 12) {throw 'Expected all 12 test modules'}
 foreach($m in $modules){
  $env:KIWI_TEST_MODULE=$m
  Write-Host "TEST $scale $m"
  $test | & "$env:KIWI_TEST_RUNTIME\python.exe" -u -
  if($LASTEXITCODE){throw "test failed $scale $m"}
 }
}
Write-Host 'FULL + DPI GREEN'
& "$portable\Kiwi\runtime\python.exe" .github/scripts/verify-release-launch.py $work
if ($LASTEXITCODE) {throw 'Portable or Setup launch failed'}
