# Runs Grafana in Docker, connected to InfluxDB, and opens it in the browser.
# Usage: powershell -ExecutionPolicy Bypass -File .\start-grafana.ps1
#
# Starts InfluxDB first (start-influxdb.ps1), so this one script starts both.
# The first run asks for a login password, connects Grafana to InfluxDB and
# imports the team dashboard (GrafanaScript.JSON). Later runs just start it
# again. Dashboards and settings are kept in a Docker volume.

$Name           = 'grafana'
$Image          = 'grafana/grafana:13.0.2'   # the version the dashboard was exported from
$Port           = 3000
$Url            = "http://localhost:$Port"
$Username       = 'admin'
$DataVolume     = 'grafana-data'
$Network        = 'telemetry'                # lets Grafana reach InfluxDB by name
$InfluxName     = 'influxdb'
$InfluxOrg      = 'my-org'
$DataSourceUid  = 'bfrlubkwxcdfkf'           # the data source ID the dashboard's panels use
$DashboardId    = 'pgt-telemetry'
$DashboardFile  = Join-Path $PSScriptRoot 'GrafanaScript.JSON'
$EnvFile        = Join-Path $PSScriptRoot '.env'

function Stop-WithError([string]$Message) {
    Write-Host $Message -ForegroundColor Red
    exit 1
}

function Wait-Grafana {
    Write-Host 'Waiting for Grafana...'
    $deadline = (Get-Date).AddSeconds(120)
    while ($true) {
        try {
            if ((Invoke-RestMethod "$Url/api/health" -TimeoutSec 3).database -eq 'ok') { return }
        } catch { }
        if ((Get-Date) -gt $deadline) { throw "Grafana is not answering. See: docker logs $Name" }
        Start-Sleep -Seconds 1
    }
}

function Send-Grafana([string]$Path, [string]$Json, [string]$Password) {
    $login = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("${Username}:$Password"))
    Invoke-RestMethod "$Url$Path" -Method Post -ContentType 'application/json' -TimeoutSec 30 `
        -Headers @{ Authorization = "Basic $login" } `
        -Body ([Text.Encoding]::UTF8.GetBytes($Json)) -ErrorAction Stop | Out-Null
}

# --- InfluxDB (also finds and starts Docker) ---
& (Join-Path $PSScriptRoot 'start-influxdb.ps1') -NoBrowser
if ($LASTEXITCODE -ne 0) { exit 1 }

if (@(docker network ls --format '{{.Name}}') -notcontains $Network) {
    docker network create $Network | Out-Null
}
$members = "$(docker network inspect $Network --format '{{range .Containers}}{{.Name}} {{end}}')".Trim() -split ' '
if ($members -notcontains $InfluxName) {
    docker network connect $Network $InfluxName
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'Could not connect InfluxDB to the Docker network (see the message above).' }
}

# --- Container ---
if (@(docker ps -a --format '{{.Names}}') -contains $Name) {
    Write-Host 'Starting the existing Grafana container...'
    docker start $Name | Out-Null
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'Could not start Grafana (see the message above).' }
    try { Wait-Grafana } catch { Stop-WithError $_.Exception.Message }
}
else {
    $firstSetup = @(docker volume ls --format '{{.Name}}') -notcontains $DataVolume

    if ($firstSetup) {
        $token = ''
        if (Test-Path $EnvFile) {
            $line = Get-Content $EnvFile | Where-Object { $_ -match '^\s*INFLUX_TOKEN\s*=' } | Select-Object -Last 1
            if ($line) { $token = ($line -split '=', 2)[1].Trim().Trim('"', "'") }
        }
        if (-not $token) { Stop-WithError "No INFLUX_TOKEN in $EnvFile, so Grafana could not read InfluxDB." }
    }

    Write-Host "Downloading $Image..."
    docker pull $Image
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'Download failed. Check your internet connection.' }

    $runArgs = @('run', '-d', '--name', $Name, '--restart', 'unless-stopped',
                 '--network', $Network,
                 '-p', "127.0.0.1:${Port}:3000",     # reachable from this computer only
                 '-v', "${DataVolume}:/var/lib/grafana")
    if ($firstSetup) {
        do {
            $secure = Read-Host "Choose a password for the Grafana '$Username' login (at least 8 characters)" -AsSecureString
            $password = (New-Object Net.NetworkCredential('', $secure)).Password
        } while ($password.Length -lt 8)
        # "-e NAME" without a value copies it from this process's environment,
        # so special characters in the password need no quoting.
        $env:GF_SECURITY_ADMIN_PASSWORD = $password
        $runArgs += '-e', 'GF_SECURITY_ADMIN_PASSWORD'
    }

    docker @runArgs $Image | Out-Null
    $started = $LASTEXITCODE -eq 0
    $env:GF_SECURITY_ADMIN_PASSWORD = $null

    try {
        if (-not $started) { throw "Could not start Grafana (see the message above). Is another program using port $Port?" }
        Wait-Grafana
        if ($firstSetup) {
            $dataSource = @{
                name = 'influxdb'; uid = $DataSourceUid; type = 'influxdb'; access = 'proxy'
                url = "http://${InfluxName}:8086"; isDefault = $true
                jsonData = @{ version = 'Flux'; organization = $InfluxOrg; defaultBucket = 'Default-data' }
                secureJsonData = @{ token = $token }
            }
            Send-Grafana '/api/datasources' ($dataSource | ConvertTo-Json -Depth 5) $password
            Write-Host 'Connected Grafana to InfluxDB'

            $spec = [IO.File]::ReadAllText($DashboardFile)
            $dashboard = '{"apiVersion":"dashboard.grafana.app/v2","kind":"Dashboard",' +
                         '"metadata":{"name":"' + $DashboardId + '"},"spec":' + $spec + '}'
            Send-Grafana '/apis/dashboard.grafana.app/v2/namespaces/default/dashboards' $dashboard $password
            Write-Host 'Imported the team dashboard'
        }
    }
    catch {
        # Remove what this run created so the next run starts clean. The volume
        # goes only if this run created it; it holds nothing of the user's yet.
        docker rm -f $Name 2>$null | Out-Null
        if ($firstSetup) { docker volume rm $DataVolume 2>$null | Out-Null }
        Stop-WithError "Grafana setup failed: $($_.Exception.Message)"
    }
}

Write-Host "Grafana is running at $Url (username: $Username)" -ForegroundColor Green
Write-Host "To stop it: docker stop $Name"
Start-Process "$Url/d/$DashboardId"
