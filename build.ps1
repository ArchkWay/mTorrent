$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = (& py -3.11 -c "import sys; print(sys.base_prefix)").Trim()
if (-not (Test-Path (Join-Path $py "pythonw.exe"))) {
    throw "Нужен Python 3.11, чтобы собрать mTorrent.exe"
}

$stage = Join-Path $root "pack\stage"
$zip = Join-Path $root "pack\app.zip"
$dist = Join-Path $root "dist"
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Path (Join-Path $stage "DLLs") | Out-Null

foreach ($name in @("python.exe", "pythonw.exe", "python3.dll", "python311.dll", "vcruntime140.dll", "vcruntime140_1.dll")) {
    Copy-Item (Join-Path $py $name) $stage
}
foreach ($name in @(
    "libcrypto-1_1.dll", "libssl-1_1.dll", "libffi-8.dll",
    "_ssl.pyd", "_socket.pyd", "_hashlib.pyd", "_ctypes.pyd", "select.pyd",
    "unicodedata.pyd", "_bz2.pyd", "_lzma.pyd", "_queue.pyd", "_overlapped.pyd",
    "_asyncio.pyd", "_decimal.pyd", "_elementtree.pyd", "pyexpat.pyd", "_uuid.pyd", "_zoneinfo.pyd"
)) {
    Copy-Item (Join-Path $py "DLLs\$name") (Join-Path $stage "DLLs")
}
foreach ($name in @("libcrypto-1_1.dll", "libssl-1_1.dll", "libffi-8.dll")) {
    Copy-Item (Join-Path $py "DLLs\$name") $stage
}

$pth = Join-Path $stage "python311._pth"
[System.IO.File]::WriteAllText($pth, "Lib`r`nDLLs`r`n.`r`n", [System.Text.Encoding]::ASCII)

$skip = @("test", "idlelib", "tkinter", "turtledemo", "ensurepip", "site-packages", "venv")
$libDst = Join-Path $stage "Lib"
New-Item -ItemType Directory -Path $libDst | Out-Null
Get-ChildItem (Join-Path $py "Lib") -Force | Where-Object { $skip -notcontains $_.Name } | ForEach-Object {
    Copy-Item $_.FullName -Destination $libDst -Recurse -Force
}
Get-ChildItem $libDst -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force

Copy-Item (Join-Path $root "app.py") $stage
Copy-Item (Join-Path $root "public") (Join-Path $stage "public") -Recurse
Copy-Item (Join-Path $root "mTorrent.ico") $stage
$engine = Join-Path $root "bin\aria2c.exe"
if (Test-Path $engine) {
    $engineDir = Join-Path $stage "bin"
    New-Item -ItemType Directory -Path $engineDir | Out-Null
    Copy-Item $engine $engineDir
    $license = Join-Path $root "bin\ARIA2-LICENSE.txt"
    if (Test-Path $license) { Copy-Item $license $engineDir }
}

& (Join-Path $stage "python.exe") -c "import app, ssl, urllib.request, zipfile, http.server; print('import-ok')"
if ($LASTEXITCODE -ne 0) { throw "Проверка Python не прошла" }

if (Test-Path $zip) { Remove-Item $zip -Force }
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::CreateFromDirectory($stage, $zip)

New-Item -ItemType Directory -Path $dist -Force | Out-Null
$csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
& $csc /nologo /target:winexe /optimize+ `
    "/win32icon:$(Join-Path $root 'mTorrent.ico')" `
    /r:System.Windows.Forms.dll /r:System.IO.Compression.dll /r:System.IO.Compression.FileSystem.dll `
    "/resource:$zip,payload" `
    "/out:$(Join-Path $dist 'mTorrent.exe')" `
    (Join-Path $root "pack\Launcher.cs")
if ($LASTEXITCODE -ne 0) { throw "Компиляция не удалась" }

$exe = Get-Item (Join-Path $dist "mTorrent.exe")
Write-Host ("{0:N1} MB  {1}" -f ($exe.Length / 1MB), $exe.FullName)
