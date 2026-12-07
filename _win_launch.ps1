$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$log = Join-Path $root "_win_launch.log"
"begin $(Get-Date -Format o)" | Set-Content $log

$procs = Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'"
foreach ($p in $procs) {
  "proc $($p.ProcessId) cmd=$($p.CommandLine)" | Add-Content $log
  if ($p.CommandLine -like '*win_desk.py*') {
    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    "killed $($p.ProcessId)" | Add-Content $log
  }
}
Start-Sleep -Seconds 1

$pyw = $null
$launcher = Join-Path $env:LOCALAPPDATA "Programs\Python\Launcher\pyw.exe"
if (Test-Path $launcher) {
  $pyw = $launcher
  $args = @("-3", (Join-Path $root "win_desk.py"))
} else {
  $pyw = Get-ChildItem (Join-Path $env:LOCALAPPDATA "Programs\Python") -Filter pythonw.exe -Recurse -ErrorAction SilentlyContinue |
    Select-Object -First 1 -ExpandProperty FullName
  $args = @((Join-Path $root "win_desk.py"))
}
if (-not $pyw) {
  "pythonw not found" | Add-Content $log
  exit 1
}
"python $pyw" | Add-Content $log
Start-Process -FilePath $pyw -ArgumentList $args -WorkingDirectory $root -Verb RunAs
"started $(Get-Date -Format o)" | Add-Content $log
