<#
.SYNOPSIS
  Trae al portátil las copias de la base de datos del servidor (S0.3). No borra nada en el servidor.

.DESCRIPTION
  1. Copia data\backups\{daily,weekly,manual} y last_backup.json desde el recurso Samba a una carpeta local.
  2. Comprueba el sha256 de la última copia y falla si tiene más de MaxAgeHours (señal de que el cron del
     servidor no está corriendo).
  3. Borra en local las copias de más de KeepDays días.
  Deja una línea por ejecución en pull.log. El código de salida (0 bien, 1 error) se ve en el Programador de
  tareas.

  Primera vez, a mano, desde PowerShell en la carpeta donde guardes este script:
      powershell -NoProfile -ExecutionPolicy Bypass -File .\pull_backups.ps1

  Programarlo cada día (PowerShell normal, sin administrador). Si a esa hora el portátil está apagado, se
  ejecuta al encenderlo:
      $a = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$PWD\pull_backups.ps1`""
      $t = New-ScheduledTaskTrigger -Daily -At 10:00
      $s = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable
      Register-ScheduledTask -TaskName "WallapopSniper-CopiaBD" -Action $a -Trigger $t -Settings $s
#>
param(
    [string]$Source = "\\100.114.8.117\Descargas_Servidor\opt_servidor\data\backups",
    [string]$Dest = (Join-Path $env:USERPROFILE "Backups\wallapop-sniper"),
    [int]$KeepDays = 30,
    [int]$MaxAgeHours = 26
)

$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path $Dest | Out-Null
$logFile = Join-Path $Dest "pull.log"

function Write-Log([string]$Message) {
    $line = "{0} {1}" -f (Get-Date -Format "yyyy-MM-ddTHH:mm:ss"), $Message
    Add-Content -Path $logFile -Value $line -Encoding UTF8
    Write-Output $line
}

try {
    if (-not (Test-Path -LiteralPath $Source)) {
        throw "No se ve el recurso $Source (¿Tailscale conectado?)"
    }

    foreach ($sub in @("daily", "weekly", "manual")) {
        $from = Join-Path $Source $sub
        if (Test-Path -LiteralPath $from) {
            # /XO: solo lo nuevo o lo más reciente; /XF .tmp-*: nunca una copia a medio escribir
            robocopy $from (Join-Path $Dest $sub) "*.db.gz" "*.json" /XO /XF ".tmp-*" /R:2 /W:5 /NP /NJH /NJS /NFL /NDL | Out-Null
            if ($LASTEXITCODE -ge 8) { throw "robocopy falló en $sub (código $LASTEXITCODE)" }
        }
    }

    Copy-Item -LiteralPath (Join-Path $Source "last_backup.json") -Destination (Join-Path $Dest "last_backup.json") -Force
    $manifest = Get-Content -LiteralPath (Join-Path $Dest "last_backup.json") -Raw -Encoding UTF8 | ConvertFrom-Json

    $localCopy = Join-Path $Dest ($manifest.file -replace "/", "\")
    if (-not (Test-Path -LiteralPath $localCopy)) { throw "Falta en local la última copia: $($manifest.file)" }
    $hash = (Get-FileHash -LiteralPath $localCopy -Algorithm SHA256).Hash.ToLower()
    if ($hash -ne $manifest.sha256) { throw "sha256 distinto en $($manifest.file): la copia se dañó al traerla" }

    $ageHours = ((Get-Date) - [datetime]$manifest.at).TotalHours
    if ($ageHours -gt $MaxAgeHours) {
        throw ("La última copia del servidor tiene {0:N0} h: revisa el cron (crontab -l en el servidor)" -f $ageHours)
    }

    $limit = (Get-Date).AddDays(-$KeepDays)
    Get-ChildItem -LiteralPath $Dest -Recurse -File -Include "*.db.gz", "config_*.json" |
        Where-Object { $_.LastWriteTime -lt $limit } |
        Remove-Item -Force

    Write-Log ("OK {0} ({1:N1} MB, sha256 verificado, de hace {2:N1} h)" -f $manifest.file, ($manifest.bytes / 1MB), $ageHours)
    exit 0
}
catch {
    Write-Log "ERROR $($_.Exception.Message)"
    exit 1
}
