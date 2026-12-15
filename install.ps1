# Installs tekstitv, Yle Teksti-TV for the terminal, on Windows 10 and 11.
#
#   irm https://raw.githubusercontent.com/YOUR_USERNAME/tekstitv/main/install.ps1 | iex
#
# Set $env:TEKSTITV_DIR to install somewhere other than %LOCALAPPDATA%\Programs\tekstitv.
# Only plain ASCII in this file: Windows PowerShell 5.1 can misread anything else.

& {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'

    $base = if ($env:TEKSTITV_BASE) { $env:TEKSTITV_BASE } else { 'https://raw.githubusercontent.com/YOUR_USERNAME/tekstitv/main' }
    $dir = if ($env:TEKSTITV_DIR) { $env:TEKSTITV_DIR } else { Join-Path $env:LOCALAPPDATA 'Programs\tekstitv' }

    # Runs Python with the given arguments and tells whether it succeeded.
    function Test-Python([string[]]$Command, [string[]]$Arguments) {
        $ErrorActionPreference = 'SilentlyContinue'
        $exe = $Command[0]
        $all = @($Command | Select-Object -Skip 1) + $Arguments
        if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { return $false }
        $global:LASTEXITCODE = 1
        try { & $exe @all 2>&1 | Out-Null } catch { return $false }
        return $LASTEXITCODE -eq 0
    }

    # The "python" that Windows itself puts on the PATH only opens the Store,
    # so each candidate has to prove that it works.
    function Find-Python {
        $check = '-c', 'import sys, ssl, zlib, ctypes; sys.exit(sys.version_info < (3, 9))'
        $candidates = @(, @('py', '-3')) + @(, @('python')) + @(, @('python3'))
        $candidates += @(Get-ChildItem (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python3*\python.exe') -ErrorAction SilentlyContinue |
            Sort-Object { [int]($_.Directory.Name -replace '\D') } -Descending | ForEach-Object { , @($_.FullName) })
        foreach ($candidate in $candidates) {
            if (Test-Python $candidate $check) { return , $candidate }
        }
    }

    $python = Find-Python
    if (-not $python) {
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            Write-Host 'tekstitv needs Python 3.9 or newer. Install it from https://www.python.org/downloads/ and run this again.' -ForegroundColor Red
            return
        }
        $answer = Read-Host 'tekstitv needs Python 3.9 or newer. Install Python 3.13 now with winget? [y/N]'
        if ($answer -notmatch '^\s*[yYkK]') {
            Write-Host 'Nothing was installed.'
            return
        }
        winget install --id Python.Python.3.13 --exact --source winget --scope user
        $python = Find-Python
        if (-not $python) {
            Write-Host 'Python was not found after the installation. Open a new PowerShell window and run this again.' -ForegroundColor Red
            return
        }
    }

    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    $script = Join-Path $dir 'tekstitv.py'
    $download = Join-Path $dir 'tekstitv.download'
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -UseBasicParsing -Uri "$base/tekstitv.py" -OutFile $download
        if (-not (Test-Python $python @('-c', 'import ast, sys; ast.parse(open(sys.argv[1], ''rb'').read())', $download))) {
            throw 'the downloaded file is damaged'
        }
        Move-Item -Force $download $script
    }
    catch {
        Remove-Item $download -Force -ErrorAction SilentlyContinue
        Write-Host "Could not install tekstitv from ${base}: $($_.Exception.Message)" -ForegroundColor Red
        return
    }

    # The launcher makes "tekstitv" work as a command in PowerShell and cmd.
    $exe, $rest = $python
    if ([IO.Path]::IsPathRooted($exe)) {
        # Batch files handle letters such as a-umlaut badly, so leave the user name out.
        $exe = '"' + $exe.Replace($env:LOCALAPPDATA, '%LOCALAPPDATA%') + '"'
    }
    $launcher = "@echo off`r`n" + ((@($exe) + @($rest | Where-Object { $_ })) -join ' ') + ' "%~dp0tekstitv.py" %*' + "`r`n"
    [IO.File]::WriteAllText((Join-Path $dir 'tekstitv.cmd'), $launcher, [Text.Encoding]::ASCII)
    Write-Host "Installed $dir"

    # Add the folder to the user's PATH, keeping %VARIABLES% in it as they are.
    $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
    $path = [string]$key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
    if (($path -split ';') -notcontains $dir) {
        $key.SetValue('Path', (($path.TrimEnd(';'), $dir | Where-Object { $_ }) -join ';'), [Microsoft.Win32.RegistryValueKind]::ExpandString)
        # Changing any variable this way tells Windows that the environment has changed.
        [Environment]::SetEnvironmentVariable('TEKSTITV_INSTALL', $null, 'User')
        Write-Host 'Added it to your PATH.'
    }
    $key.Close()
    if (($env:Path -split ';') -notcontains $dir) { $env:Path = $env:Path.TrimEnd(';') + ';' + $dir }
    Write-Host 'Start it with: tekstitv'
}
