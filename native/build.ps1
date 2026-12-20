param(
    [Parameter(Mandatory)]
    [string]$SdkPath,
    [string]$Toolset = 'v143',
    [switch]$Engine,
    [string]$BuildPython,
    [string]$CrtPath
)

$ErrorActionPreference = 'Stop'
$sdk = (Resolve-Path -LiteralPath $SdkPath).Path
if (-not (Test-Path -LiteralPath (Join-Path $sdk 'foobar2000\SDK\foobar2000_SDK.vcxproj') -PathType Leaf)) {
    throw 'SdkPath must point to the extracted foobar2000 SDK.'
}
$finder = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Microsoft Visual Studio\Installer\vswhere.exe'
$msbuild = & $finder -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -find 'MSBuild\**\Bin\MSBuild.exe' | Select-Object -First 1
if (-not $msbuild) { throw 'Install the Visual Studio C++ desktop tools before building.' }

$project = Join-Path $PSScriptRoot 'foo_sonic_mert.vcxproj'
& $msbuild $project /m /nologo /v:minimal /p:Configuration=Release /p:Platform=x64 "/p:PlatformToolset=$Toolset" "/p:FoobarSdkRoot=$sdk"
if ($LASTEXITCODE -ne 0) { throw "Build failed with exit code $LASTEXITCODE." }

$repo = Split-Path -Parent $PSScriptRoot
$dist = Join-Path $repo 'data\native-build'
$dll = Join-Path $dist 'bin\foo_sonic_mert.dll'
$output = Join-Path $dist 'foo_sonic_mert-1.2.0-x64.fb2k-component'
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$temporary = $output + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
try {
    $archive = [IO.Compression.ZipFile]::Open($temporary, [IO.Compression.ZipArchiveMode]::Create)
    try {
        [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $dll, 'foo_sonic_mert.dll')
    } finally {
        $archive.Dispose()
    }
    Move-Item -LiteralPath $temporary -Destination $output -Force
} finally {
    if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary }
}
Get-Item -LiteralPath $output

if (-not $Engine) { return }
if (-not $CrtPath) {
    $installation = & $finder -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    $redist = Join-Path $installation 'VC\Redist\MSVC'
    $runtimeFolder = "x64\Microsoft.VC$($Toolset.TrimStart('v')).CRT"
    $CrtPath = Get-ChildItem -LiteralPath $redist -Directory |
        Where-Object Name -Match '^\d+\.\d+\.\d+$' |
        Sort-Object { [version]$_.Name } -Descending |
        ForEach-Object { Join-Path $_.FullName $runtimeFolder } |
        Where-Object { Test-Path -LiteralPath $_ -PathType Container } |
        Select-Object -First 1
    if (-not $CrtPath) { throw 'Install the Visual Studio x64 CRT redistributable files or pass -CrtPath.' }
}
$pythonFlags = @()
if (-not $BuildPython) {
    $BuildPython = Join-Path $repo '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $BuildPython -PathType Leaf)) {
        $BuildPython = 'py'
        $pythonFlags = @('-3.13')
    }
}
& $BuildPython @pythonFlags (Join-Path $PSScriptRoot 'package_bundle.py') --sdk $sdk --crt $CrtPath
if ($LASTEXITCODE -ne 0) { throw "Packaging failed with exit code $LASTEXITCODE." }
& $BuildPython @pythonFlags (Join-Path $PSScriptRoot 'package_bundle.py') --gpu
if ($LASTEXITCODE -ne 0) { throw "GPU add-on packaging failed with exit code $LASTEXITCODE." }
