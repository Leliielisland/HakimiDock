[CmdletBinding()]
param(
    [string]$Python = 'python',
    [string]$Tag,
    [switch]$ValidateOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$pythonExe = (Get-Command $Python -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$spec = Join-Path $root 'HakimiDesktopDock.spec'
$info = Join-Path $root 'version_info.txt'
$ico = Join-Path $root 'assets/hakimi-dock.ico'
$product = [regex]::Match((Get-Content -LiteralPath $info -Raw), "StringStruct\('ProductVersion', '([^']+)'\)")
if (-not $product.Success -or $product.Groups[1].Value -notmatch '^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$') {
    throw 'version_info.txt must specify a valid ProductVersion.'
}
$releaseTag = 'v' + $product.Groups[1].Value
if ($Tag -and $Tag -cne $releaseTag) {
    throw "Requested tag $Tag does not match ProductVersion $releaseTag."
}

$validate = @'
import platform
import struct
import sys
from pathlib import Path

if sys.platform != 'win32' or struct.calcsize('P') != 8 or platform.machine().upper() not in ('AMD64', 'X86_64'):
    raise SystemExit('A Windows x64 Python interpreter is required.')
for name in sys.argv[1:3]:
    path = Path(name)
    compile(path.read_bytes(), path.name, 'exec')

icon = Path(sys.argv[3]).read_bytes()
reserved, kind, count = struct.unpack_from('<HHH', icon)
if reserved != 0 or kind != 1 or count < 2 or len(icon) < 6 + 16 * count:
    raise SystemExit('Invalid Windows ICO header or directory.')
sizes = set()
for index in range(count):
    width, height, _, _, _, _, length, offset = struct.unpack_from('<BBBBHHII', icon, 6 + 16 * index)
    if not length or offset < 6 + 16 * count or offset + length > len(icon):
        raise SystemExit('Invalid Windows ICO image offsets.')
    sizes.add((width or 256, height or 256))
if not {(16, 16), (32, 32), (256, 256)} <= sizes:
    raise SystemExit('Missing required icon sizes.')
'@
& $pythonExe -c $validate $spec $info $ico
if ($LASTEXITCODE -ne 0) { throw 'Static packaging validation failed.' }

if ($ValidateOnly) {
    Write-Output "Validated spec, version information, Windows x64 interpreter and icon for $releaseTag."
    return
}

& $pythonExe -c 'import PyInstaller; from PySide6 import QtCore; import pythoncom'
if ($LASTEXITCODE -ne 0) { throw 'Install requirements.txt in a Windows x64 CPython 3.12 environment.' }
& git -C $root diff --quiet HEAD --
if ($LASTEXITCODE -ne 0) { throw 'Commit the build sources so that the bundled source matches the executable.' }

$dist = Join-Path $root 'dist'
$work = Join-Path $root 'build'
& $pythonExe -m PyInstaller --noconfirm --clean --distpath $dist --workpath $work $spec
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }

$applicationDir = Join-Path $dist 'HakimiDesktopDock'
$executable = Join-Path $applicationDir 'HakimiDesktopDock.exe'
$runtime = Join-Path $applicationDir '_internal'
$qtPlugins = Join-Path $runtime 'PySide6/plugins'
foreach ($file in @(
    $executable,
    (Join-Path $qtPlugins 'platforms/qwindows.dll'),
    (Join-Path $qtPlugins 'platforms/qoffscreen.dll'),
    (Join-Path $runtime 'PySide6/Qt6Core.dll'),
    (Join-Path $qtPlugins 'imageformats/qico.dll'),
    (Join-Path $runtime 'assets/hakimi-dock.ico'),
    (Join-Path $runtime 'assets/gemini-smile.png'),
    (Join-Path $runtime 'assets/gemini-curious.png')
)) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw "Bundle is missing $file" }
}

Copy-Item -LiteralPath @((Join-Path $root 'README.md'), (Join-Path $root 'LICENSE'),
    (Join-Path $root 'CHANGELOG.md'), (Join-Path $root 'THIRD_PARTY_NOTICES.md'),
    (Join-Path $root 'ASSETS_LICENSE.md')) -Destination $applicationDir
$notices = @'
import importlib.metadata
import platform
import shutil
import struct
import sys
from pathlib import Path

from PySide6.QtCore import qVersion

bundle = Path(sys.argv[1])
exe = (bundle / 'HakimiDesktopDock.exe').read_bytes()
header, = struct.unpack_from('<I', exe, 0x3C)
if exe[header:header + 4] != b'PE\x00\x00' or struct.unpack_from('<H', exe, header + 4)[0] != 0x8664:
    raise SystemExit('Built program is not a Windows x64 PE executable.')
if struct.unpack_from('<H', exe, header + 24 + 68)[0] != 2:
    raise SystemExit('Built program does not use the Windows GUI subsystem.')

licenses = bundle / 'licenses'
licenses.mkdir(exist_ok=True)
shutil.copyfile(Path(sys.base_prefix) / 'LICENSE.txt', licenses / 'CPython-LICENSE.txt')
version = platform.python_version()
release_id = version.replace('.', '')
versions = [f'CPython {version} (https://www.python.org/downloads/release/python-{release_id}/)']
qt_version = qVersion()
if qt_version != importlib.metadata.version('PySide6-Essentials'):
    raise SystemExit('The active Qt runtime does not match the PySide6-Essentials wheel.')
versions.append(f'Qt {qt_version}')
shutil.copyfile(Path(sys.argv[2]), licenses / 'LGPL-3.0-only.txt')
for name in ('PySide6-Essentials', 'shiboken6', 'pywin32', 'PyInstaller'):
    dist = importlib.metadata.distribution(name)
    versions.append(f'{name} {dist.version}')
    files = [item for item in dist.files or () if not item.is_absolute() and '..' not in item.parts]
    notices = [
        item for item in files
        if item.name.casefold() in ('license', 'license.txt')
        or (name in ('PySide6-Essentials', 'shiboken6') and item.parent.name in ('licenses', 'sboms'))
    ]
    if name != 'PyInstaller' and not notices:
        raise SystemExit(f'No upstream legal or component inventory files were found for {name}.')
    for item in notices:
        target = licenses / name / item
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(dist.locate_file(item), target)
(bundle / 'BUILD_VERSIONS.txt').write_text('\n'.join(versions) + '\n', encoding='utf-8')
'@
& $pythonExe -c $notices $applicationDir (Join-Path $root 'licenses/LGPL-3.0-only.txt')
if ($LASTEXITCODE -ne 0) { throw 'Executable or licensing verification failed.' }

& git -C $root diff --quiet HEAD --
if ($LASTEXITCODE -ne 0) { throw 'The source tree changed during the build.' }
$sourceArchive = Join-Path $applicationDir 'HakimiDesktopDock-source.zip'
& git -C $root archive --format=zip --prefix=HakimiDesktopDock-source/ "--output=$sourceArchive" HEAD
if ($LASTEXITCODE -ne 0) { throw 'Could not include the corresponding application source.' }

Add-Type -AssemblyName System.IO.Compression.FileSystem
$archiveName = "HakimiDesktopDock-$releaseTag-win64.zip"
$archivePath = Join-Path $dist $archiveName
$temporaryArchive = "$archivePath.tmp"
if (Test-Path -LiteralPath $temporaryArchive) { Remove-Item -LiteralPath $temporaryArchive }
[IO.Compression.ZipFile]::CreateFromDirectory(
    $applicationDir, $temporaryArchive, [IO.Compression.CompressionLevel]::Optimal, $true
)
Move-Item -LiteralPath $temporaryArchive -Destination $archivePath -Force
$sha = (Get-FileHash -LiteralPath $archivePath -Algorithm SHA256).Hash.ToLowerInvariant()
[IO.File]::WriteAllText("$archivePath.sha256", "$sha  $archiveName`n", [Text.Encoding]::ASCII)
Write-Output $archivePath
Write-Output "$archivePath.sha256"
