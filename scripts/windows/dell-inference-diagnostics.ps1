<#
.SYNOPSIS
  Read-only hardware and Ollama offload diagnostics for the Dell inference resource (#286).

.DESCRIPTION
  Reports CPU, RAM, GPU, dedicated/shared GPU memory use, Ollama version, resident
  models and their GPU/CPU split, OLLAMA_* settings and the offload lines of the most
  recent Ollama server log. Emits one JSON document on stdout.

  It changes nothing: it does not start, stop or reconfigure services, does not pull,
  load or unload models, calls no generation endpoint and writes no file unless
  -OutFile is given. Only Ollama's listing endpoints (GET /api/version, /api/tags,
  /api/ps) are read. The Windows user name is redacted from paths so the output can be
  attached to an issue.

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\dell-inference-diagnostics.ps1 -OutFile dell-diag.json
#>
[CmdletBinding()]
param(
    [string]$OllamaUrl = 'http://127.0.0.1:11434',
    [int]$LogLines = 400,
    [string]$OutFile
)

$ErrorActionPreference = 'SilentlyContinue'
$user = [regex]::Escape($env:USERNAME)

function Redact([string]$text) {
    if (-not $text) { return $text }
    return ($text -replace "(?i)\\Users\\$user", '\Users\<user>')
}

function Try-Json($path) {
    try { return Invoke-RestMethod -Method Get -Uri ($OllamaUrl.TrimEnd('/') + $path) -TimeoutSec 5 }
    catch { return @{ error = $_.Exception.GetType().Name } }
}

$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$cs = Get-CimInstance Win32_ComputerSystem
$os = Get-CimInstance Win32_OperatingSystem
$dimms = Get-CimInstance Win32_PhysicalMemory

# Win32_VideoController.AdapterRAM is a 32-bit field (caps at 4 GB); prefer the driver registry value.
$gpus = foreach ($vc in Get-CimInstance Win32_VideoController) {
    $qw = $null
    Get-ChildItem 'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}' |
        ForEach-Object {
            $p = Get-ItemProperty $_.PSPath
            if ($p.DriverDesc -eq $vc.Name -and $p.'HardwareInformation.qwMemorySize') {
                $qw = [int64]$p.'HardwareInformation.qwMemorySize'
            }
        }
    [ordered]@{
        name = $vc.Name; driver_version = $vc.DriverVersion; status = $vc.Status
        adapter_ram_bytes_32bit = $vc.AdapterRAM; dedicated_memory_bytes = $qw
    }
}

$nvidia = $null
$smi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if ($smi) {
    $fields = 'name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,power.draw,driver_version,compute_cap'
    $rows = & $smi.Source "--query-gpu=$fields" '--format=csv,noheader,nounits'
    $nvidia = foreach ($r in $rows) {
        $v = $r -split ',\s*'
        [ordered]@{ name = $v[0]; memory_total_mib = $v[1]; memory_used_mib = $v[2]; memory_free_mib = $v[3]
            utilization_pct = $v[4]; temperature_c = $v[5]; power_w = $v[6]; driver = $v[7]; compute_cap = $v[8] }
    }
    $apps = & $smi.Source '--query-compute-apps=pid,process_name,used_memory' '--format=csv,noheader,nounits'
    $nvidia = [ordered]@{ gpus = @($nvidia); compute_apps = @($apps | ForEach-Object { Redact $_ }) }
}

# Windows GPU performance counters work for any vendor (NVIDIA, AMD, Intel).
$gpuCounters = $null
$samples = (Get-Counter -Counter @(
        '\GPU Adapter Memory(*)\Dedicated Usage', '\GPU Adapter Memory(*)\Shared Usage',
        '\GPU Process Memory(*)\Dedicated Usage') -ErrorAction SilentlyContinue).CounterSamples
if ($samples) {
    $ollamaPids = @(Get-Process -Name 'ollama*' -ErrorAction SilentlyContinue | ForEach-Object { "pid_$($_.Id)_" })
    $gpuCounters = [ordered]@{
        adapter = @($samples | Where-Object { $_.Path -like '*gpu adapter memory*' } |
            ForEach-Object { [ordered]@{ counter = $_.Path; bytes = [int64]$_.CookedValue } })
        ollama_process_dedicated = @($samples | Where-Object {
                $s = $_; $_.Path -like '*gpu process memory*' -and ($ollamaPids | Where-Object { $s.InstanceName -like "*$_*" })
            } | ForEach-Object { [ordered]@{ instance = $_.InstanceName; bytes = [int64]$_.CookedValue } })
    }
}

$procs = @(Get-Process -Name 'ollama*' -ErrorAction SilentlyContinue | ForEach-Object {
        [ordered]@{ name = $_.ProcessName; id = $_.Id; working_set_bytes = $_.WorkingSet64
            private_bytes = $_.PrivateMemorySize64; cpu_seconds = [math]::Round($_.CPU, 1)
            priority = "$($_.PriorityClass)"; start_time = "$($_.StartTime)" }
    })
$services = @(Get-Service -Name '*ollama*' -ErrorAction SilentlyContinue |
    ForEach-Object { [ordered]@{ name = $_.Name; status = "$($_.Status)"; start_type = "$($_.StartType)" } })
$envs = [ordered]@{}
foreach ($scope in 'Process', 'User', 'Machine') {
    $vars = [Environment]::GetEnvironmentVariables($scope)
    foreach ($k in $vars.Keys) { if ($k -like 'OLLAMA_*') { $envs["$scope.$k"] = Redact "$($vars[$k])" } }
}

$ps = Try-Json '/api/ps'
$resident = @()
if ($ps.models) {
    $resident = @($ps.models | ForEach-Object {
            $gpuFrac = if ($_.size) { [math]::Round($_.size_vram / $_.size, 4) } else { $null }
            [ordered]@{ name = $_.name; size_bytes = $_.size; size_vram_bytes = $_.size_vram; gpu_fraction = $gpuFrac
                cpu_fraction = if ($null -ne $gpuFrac) { [math]::Round(1 - $gpuFrac, 4) } else { $null }
                context_length = $_.context_length; expires_at = $_.expires_at
                quantization = $_.details.quantization_level; parameter_size = $_.details.parameter_size }
        })
}

# Offload decisions from the server log: layers placed on GPU, memory estimates, KV cache and context.
$logPath = Join-Path $env:LOCALAPPDATA 'Ollama\server.log'
$offload = @()
if (Test-Path $logPath) {
    $pattern = 'offload|layers\.(model|offload|split)|memory\.(required|available)|n_ctx|kv_cache|KvSize|' +
        'flash_attn|num_gpu|library=|compute=|total_vram|available_vram|insufficient|truncat'
    $offload = @(Get-Content $logPath -Tail $LogLines | Select-String -Pattern $pattern |
        Select-Object -Last 60 | ForEach-Object { Redact $_.Line })
}

$doc = [ordered]@{
    kind = 'rootedops.dell_windows_diagnostics'; schema_version = 1
    observed_at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    read_only = $true
    cpu = [ordered]@{ name = $cpu.Name; cores = $cpu.NumberOfCores; logical = $cpu.NumberOfLogicalProcessors
        max_mhz = $cpu.MaxClockSpeed; load_pct = $cpu.LoadPercentage }
    memory = [ordered]@{ total_bytes = $cs.TotalPhysicalMemory; free_bytes = [int64]$os.FreePhysicalMemory * 1024
        modules = @($dimms | ForEach-Object { [ordered]@{ bytes = $_.Capacity; speed_mts = $_.Speed } }) }
    system = [ordered]@{ model = $cs.Model; os = $os.Caption; build = $os.BuildNumber
        power_plan = (Get-CimInstance -Namespace root\cimv2\power Win32_PowerPlan | Where-Object IsActive).ElementName }
    gpus = @($gpus); nvidia_smi = $nvidia; gpu_counters = $gpuCounters
    ollama = [ordered]@{ url = $OllamaUrl; version = (Try-Json '/api/version').version
        installed = @((Try-Json '/api/tags').models | ForEach-Object { $_.name })
        resident = $resident; processes = $procs; services = $services; environment = $envs
        log_path = Redact $logPath; offload_log = $offload }
}

$json = $doc | ConvertTo-Json -Depth 8
if ($OutFile) { $json | Set-Content -Path $OutFile -Encoding UTF8 }
$json
