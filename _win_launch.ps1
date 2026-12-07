$log = "d:\coding\mom_live\_win_launch.log"
"begin $(Get-Date -Format o)" | Set-Content $log
$procs = Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'"
foreach ($p in $procs) {
  "proc $($p.ProcessId) cmd=$($p.CommandLine)" | Add-Content $log
  $hit = $p.CommandLine -like '*win_desk.py*' -or [string]::IsNullOrWhiteSpace($p.CommandLine)
  if ($hit) {
    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    "killed $($p.ProcessId)" | Add-Content $log
  }
}
Start-Sleep -Seconds 1
$py = "C:\Users\Administrator\AppData\Local\Programs\Python\Python312\pythonw.exe"
Start-Process -FilePath $py -ArgumentList 'd:\coding\mom_live\win_desk.py' -WorkingDirectory 'd:\coding\mom_live'
"started $(Get-Date -Format o)" | Add-Content $log
