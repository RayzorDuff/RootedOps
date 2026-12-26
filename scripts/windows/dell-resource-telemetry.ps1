<#
.SYNOPSIS
  Physical-memory and paging telemetry for the Dell inference resource, with an optional local memory guard (#286).

.DESCRIPTION
  Serves the latest sample as JSON at http://127.0.0.1:<Port>/ (loopback only, no administrator rights needed) and
  appends samples to -LogFile. The Linux side reads it through an SSH forward (ROOTEDOPS_DELL_TELEMETRY_URL) to admit
  large models and to stop runs that thrash.

  Without -Guard it only reads. With -Guard, if available physical memory stays below -FloorGiB for -SustainSeconds it
  asks the local Ollama server to unload the resident models (keep_alive 0). That works even if the tunnel is down.
  It never pulls, creates, copies or deletes a model, and never touches Ollama's configuration or service.

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\dell-resource-telemetry.ps1 -Guard -LogFile dell-telemetry.jsonl
#>
[CmdletBinding()]
param(
    [int]$Port = 11436,
    [string]$OllamaUrl = 'http://127.0.0.1:11434',
    [int]$IntervalSeconds = 10,
    [double]$FloorGiB = 3.0,
    [int]$SustainSeconds = 120,
    [switch]$Guard,
    [string]$LogFile
)

$ErrorActionPreference = 'Stop'

function Get-Sample {
    $mem = Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory
    $os = Get-CimInstance Win32_OperatingSystem
    $vram = $null
    $smi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
    if ($smi) {
        $row = & $smi.Source '--query-gpu=memory.used' '--format=csv,noheader,nounits' | Select-Object -First 1
        if ($row) { $vram = [int]$row }
    }
    $working = (Get-Process -Name 'ollama*' -ErrorAction SilentlyContinue | Measure-Object WorkingSet64 -Sum).Sum
    [ordered]@{
        kind = 'rootedops.dell_resource_sample'; schema_version = 1
        observed_at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
        available_bytes = [int64]$mem.AvailableBytes
        total_bytes = [int64]$os.TotalVisibleMemorySize * 1024
        pages_per_s = [double]$mem.PagesPersec
        committed_percent = [double]$mem.PercentCommittedBytesInUse
        vram_used_mib = $vram
        ollama_working_set_bytes = [int64]$working
    }
}

function Unload-Models {
    $resident = Invoke-RestMethod -Method Get -Uri "$OllamaUrl/api/ps" -TimeoutSec 10
    foreach ($m in @($resident.models)) {
        $body = @{ model = $m.name; keep_alive = 0 } | ConvertTo-Json -Compress
        Invoke-RestMethod -Method Post -Uri "$OllamaUrl/api/generate" -Body $body -ContentType 'application/json' -TimeoutSec 60 | Out-Null
        Write-Warning "guard: asked Ollama to unload $($m.name)"
    }
}

$listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port)
$listener.Start()
Write-Host "Serving memory telemetry on http://127.0.0.1:$Port/ (guard: $($Guard.IsPresent)). Ctrl+C stops."
$latest = $null
$next = Get-Date
$lowSince = $null
try {
    while ($true) {
        if ((Get-Date) -ge $next) {
            $next = (Get-Date).AddSeconds($IntervalSeconds)
            try {
                $latest = Get-Sample | ConvertTo-Json -Compress
                if ($LogFile) { Add-Content -Path $LogFile -Value $latest -Encoding UTF8 }
                $available = ($latest | ConvertFrom-Json).available_bytes / 1GB
                if ($available -lt $FloorGiB) {
                    if (-not $lowSince) { $lowSince = Get-Date }
                    if ($Guard -and ((Get-Date) - $lowSince).TotalSeconds -ge $SustainSeconds) {
                        Unload-Models
                        $lowSince = $null
                    }
                } else { $lowSince = $null }
            } catch { Write-Warning "sample failed: $($_.Exception.Message)" }
        }
        if ($listener.Pending()) {
            $client = $listener.AcceptTcpClient()
            try {
                $client.ReceiveTimeout = 2000
                $stream = $client.GetStream()
                $buffer = New-Object byte[] 4096
                [void]$stream.Read($buffer, 0, $buffer.Length)
                $body = [Text.Encoding]::UTF8.GetBytes([string]$latest)
                $status = if ($latest) { '200 OK' } else { '503 Service Unavailable' }
                $head = [Text.Encoding]::ASCII.GetBytes("HTTP/1.1 $status`r`nContent-Type: application/json`r`nContent-Length: $($body.Length)`r`nConnection: close`r`n`r`n")
                $stream.Write($head, 0, $head.Length)
                $stream.Write($body, 0, $body.Length)
            } catch {
                Write-Warning "request failed: $($_.Exception.Message)"
            } finally { $client.Close() }
        } else {
            Start-Sleep -Milliseconds 200
        }
    }
} finally {
    $listener.Stop()
}
