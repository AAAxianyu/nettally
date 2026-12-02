# 构建 Windows 安装包：dist\NetTally-<版本>-windows-x64-setup.exe 和便携版 .zip
# 依赖：Python 3（带 tkinter）+ pyinstaller + psutil、Inno Setup 6
param([string]$Version = "")
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

if (-not $Version) {
  $Version = (Select-String -Path nettally.py -Pattern '__version__ = "(.+?)"').Matches[0].Groups[1].Value
}
$Version = $Version.TrimStart("v")

Remove-Item -Recurse -Force build, dist -ErrorAction SilentlyContinue

# nettally.exe：命令行版；nettallyw.exe：无控制台版，供后台采样和桌面卡片使用
$common = @("--onefile", "--clean", "--noconfirm", "--hidden-import", "widget_tk", "--hidden-import", "psutil",
            "--distpath", "dist", "--workpath", "build\pyi", "--specpath", "build")
pyinstaller @common --name nettally nettally.py
if ($LASTEXITCODE -ne 0) { throw "pyinstaller (console) failed" }
pyinstaller @common --windowed --name nettallyw nettally.py
if ($LASTEXITCODE -ne 0) { throw "pyinstaller (windowed) failed" }
.\dist\nettally.exe --version

$iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
if (-not (Test-Path $iscc)) {
  choco install innosetup -y --no-progress | Out-Null
}
& $iscc "/DMyAppVersion=$Version" "packaging\windows\nettally.iss"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }

Compress-Archive -Force -Path dist\nettally.exe, dist\nettallyw.exe `
  -DestinationPath "dist\NetTally-$Version-windows-x64.zip"
Get-ChildItem dist
