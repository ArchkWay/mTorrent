$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path

function Get-BuildPython {
    $candidates = @()
    foreach ($arg in @("-3.11", "-3")) {
        try {
            $prefix = (& py $arg -c "import sys; print(sys.base_prefix)" 2>$null)
            if ($LASTEXITCODE -eq 0 -and $prefix) { $candidates += $prefix.Trim() }
        } catch {}
    }
    $local = Join-Path $env:LOCALAPPDATA "Programs\Python"
    if (Test-Path $local) {
        Get-ChildItem $local -Directory -Filter "Python3*" | Sort-Object Name -Descending | ForEach-Object {
            $candidates += $_.FullName
        }
    }
    foreach ($prefix in $candidates) {
        $pythonw = Join-Path $prefix "pythonw.exe"
        if (-not (Test-Path $pythonw)) { continue }
        $ver = & (Join-Path $prefix "python.exe") -c "import sys; print('%d.%d' % sys.version_info[:2])"
        if ($LASTEXITCODE -ne 0) { continue }
        $parts = $ver.Trim().Split(".")
        $major = [int]$parts[0]
        $minor = [int]$parts[1]
        if ($major -gt 3 -or ($major -eq 3 -and $minor -ge 11)) {
            return @{ Prefix = $prefix; Tag = "$major$minor" }
        }
    }
    throw "Нужен Python 3.11 или новее, чтобы собрать mTorrent.exe"
}

$buildPy = Get-BuildPython
$py = $buildPy.Prefix
$tag = $buildPy.Tag
$pyDll = "python$tag.dll"
$pthName = "python$tag._pth"
if (-not (Test-Path (Join-Path $py $pyDll))) {
    throw "В $py нет $pyDll"
}

$stage = Join-Path $root "pack\stage"
$zip = Join-Path $root "pack\app.zip"
$dist = Join-Path $root "dist"
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Path (Join-Path $stage "DLLs") | Out-Null

foreach ($name in @("python.exe", "pythonw.exe", "python3.dll", $pyDll, "vcruntime140.dll", "vcruntime140_1.dll")) {
    $src = Join-Path $py $name
    if (-not (Test-Path $src)) { throw "Не найден $src" }
    Copy-Item $src $stage
}

$dllDir = Join-Path $py "DLLs"
$neededDlls = @(
    "libcrypto-3.dll", "libssl-3.dll", "libcrypto-1_1.dll", "libssl-1_1.dll",
    "libffi-8.dll", "zlib1.dll", "libtommath.dll",
    "_ssl.pyd", "_socket.pyd", "_hashlib.pyd", "_ctypes.pyd", "select.pyd",
    "unicodedata.pyd", "_bz2.pyd", "_lzma.pyd", "_queue.pyd", "_overlapped.pyd",
    "_asyncio.pyd", "_decimal.pyd", "_elementtree.pyd", "pyexpat.pyd", "_uuid.pyd",
    "_zoneinfo.pyd", "_zstd.pyd"
)
foreach ($name in $neededDlls) {
    $src = Join-Path $dllDir $name
    if (-not (Test-Path $src)) { $src = Join-Path $py $name }
    if (Test-Path $src) {
        Copy-Item $src (Join-Path $stage "DLLs") -Force
        if ($name -like "lib*.dll" -or $name -eq "zlib1.dll") {
            Copy-Item $src $stage -Force
        }
    }
}

$requiredNative = @("_ssl.pyd", "_socket.pyd", "_hashlib.pyd", "_ctypes.pyd", "select.pyd")
foreach ($name in $requiredNative) {
    if (-not (Test-Path (Join-Path $stage "DLLs\$name"))) {
        throw "Не найден $name в $py"
    }
}

$pth = Join-Path $stage $pthName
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

Push-Location $stage
try {
    & (Join-Path $stage "python.exe") -c "import app, ssl, urllib.request, zipfile, http.server; print('import-ok')"
    if ($LASTEXITCODE -ne 0) { throw "Проверка Python не прошла" }
} finally {
    Pop-Location
}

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
