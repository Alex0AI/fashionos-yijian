#Requires -Version 5.1
<#
.SYNOPSIS
Wait for the official Gemma downloads and switch a running USB-connected 衣见 board.
.DESCRIPTION
Run this with the downloader left running. It never reads or transfers .part files.
The board keeps its current voice service throughout staging, and rolls back the
service switch if the Windows client cannot confirm model readiness over ADB.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string] $AdbPath,
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9._:-]+$')][string] $Device,
    [Parameter(Mandatory)][string] $CacheDir,
    [Parameter(Mandatory)][string] $BoardProject,
    [Parameter(Mandatory)][string] $BoardCache,
    [ValidatePattern('^yijian(?:-[a-z0-9]+)*$')][string] $VoiceUnit = 'yijian-voice',
    [ValidatePattern('^yijian(?:-[a-z0-9]+)*$')][string] $FullUnit = 'yijian-full',
    [ValidateRange(1, 65535)][int] $ForwardPort = 18080,
    [ValidateRange(1, 65535)][int] $BoardPort = 8080,
    [ValidateRange(1, 1440)][int] $WaitMinutes = 360,
    [ValidateRange(45, 600)][int] $StartTimeoutSeconds = 180,
    [string] $PhotoPath,
    [string] $SmokeResultPath
)

$ErrorActionPreference = 'Stop'
$Adb = (Resolve-Path -LiteralPath $AdbPath).ProviderPath
$Cache = (Resolve-Path -LiteralPath $CacheDir).ProviderPath

foreach ($directory in @($BoardProject, $BoardCache)) {
    if ($directory -notmatch '^/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*$' -or
        $directory -match '(?:^|/)\.{1,2}(?:/|$)') {
        throw 'Board directories must be absolute, normalized Linux paths without spaces.'
    }
}
if ($VoiceUnit -eq $FullUnit) { throw 'Voice and full service names must be distinct.' }
if (([bool]$PhotoPath) -ne ([bool]$SmokeResultPath)) {
    throw 'Supply PhotoPath and SmokeResultPath together.'
}
if ($PhotoPath) {
    $Photo = Get-Item -LiteralPath $PhotoPath
    $SmokeOutput = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($SmokeResultPath)
    if ($Photo.PSIsContainer -or $Photo.Length -le 0 -or $Photo.Length -gt 12MB -or $Photo.FullName -eq $SmokeOutput) {
        throw 'Supply a photo file under 12 MiB and a different result path.'
    }
    if (-not (Test-Path -LiteralPath (Split-Path -Parent $SmokeOutput) -PathType Container) -or
        (Test-Path -LiteralPath $SmokeOutput -PathType Container)) {
        throw 'The smoke result parent must exist and the result path cannot be a directory.'
    }
}

function Invoke-Adb([string[]] $ArgumentList) {
    $output = @(& $Adb -s $Device @ArgumentList)
    $code = $LASTEXITCODE
    if ($code -ne 0) {
        throw "ADB operation $($ArgumentList[0]) exited with code $code."
    }
    return ($output -join "`n")
}

function Quote-Linux([string] $Value) {
    $single = [string][char]39
    $escaped = $single + [string][char]34 + $single + [string][char]34 + $single
    return $single + $Value.Replace($single, $escaped) + $single
}

function Get-GemmaManifest {
    $archive = Join-Path $Cache 's100p_gemma4_demo.tar.gz'
    $archiveHash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash
    if ($archiveHash -ne '82c29f28d09e8d901bd9a83eb9f0af64e4cfcf7113a59a42ea4f8c302726ef08') {
        throw 'The local official Gemma demo archive does not match the pinned checksum.'
    }
    $manifestJson = @(& tar.exe -xOzf $archive s100p_gemma4_demo/models.json)
    if ($LASTEXITCODE -ne 0) { throw 'Could not read the pinned Gemma manifest.' }
    $manifest = ($manifestJson -join "`n") | ConvertFrom-Json
    $hashes = @{
        'model/gemma4-e2b_vit_ptq.hbm' = '470791849d21cffadb388cc61c8f4b1452078c1722d302fd8a8ac775ee9769f1'
        'model/gemma4-e2b_lm_chunk_256_cache_4096_ptq.hbm' = '3e4d4940051e4e8dc0cb434e972e7aae75d49504da3fac435e303f68af73a25f'
        'model/tok_embeddings.bin' = '43552a4faeee1929ad6ab818e52b459c0d70e4b183897e181a2e4709f36523a9'
        'tokenizer/tokenizer.json' = 'cc8d3a0ce36466ccc1278bf987df5f71db1719b9ca6b4118264f45cb627bfe0f'
        'tokenizer/tokenizer_config.json' = '0a72ad6ec6ede4647b26cbbded250707f7230ade365d97cb5143cf4052fa3af8'
    }
    if (@($manifest.files).Count -ne $hashes.Count) { throw 'Unexpected Gemma manifest length.' }
    $seen = @{}
    foreach ($item in $manifest.files) {
        if (-not $hashes.ContainsKey($item.path) -or $seen.ContainsKey($item.path) -or
            $item.url -cne "https://archive.d-robotics.cc/downloads/rdk_model_zoo/rdk_s100/gemma4_e2b/$($item.path)" -or
            ($item.sha256 -and $item.sha256 -ne $hashes[$item.path])) {
            throw "Unexpected record in pinned Gemma manifest: $($item.path)."
        }
        $seen[$item.path] = $true
        [pscustomobject]@{
            Name = [string]$item.path
            Length = [long]$item.bytes
            Sha256 = $hashes[$item.path]
            LocalPath = Join-Path $Cache $item.path
        }
    }
}

function Wait-ForGemma([object[]] $Files) {
    $deadline = [DateTime]::UtcNow.AddMinutes($WaitMinutes)
    do {
        $missing = @()
        foreach ($file in $Files) {
            $local = Get-Item -LiteralPath $file.LocalPath -ErrorAction SilentlyContinue
            if (-not $local -or $local.Length -ne $file.Length) { $missing += $file.Name }
            if ($local -and $local.Length -gt $file.Length) {
                throw "Final Gemma file exceeds the pinned length: $($file.Name)."
            }
        }
        if ($missing.Count -eq 0) { break }
        if ([DateTime]::UtcNow -ge $deadline) {
            throw "Timed out waiting for complete Gemma files: $($missing -join ', ')."
        }
        Write-Host "Waiting for downloader to finish: $($missing -join ', ')"
        Start-Sleep -Seconds 30
    } while ($true)
    foreach ($file in $Files) {
        $fingerprint = (Get-FileHash -LiteralPath $file.LocalPath -Algorithm SHA256).Hash
        if ($fingerprint -ne $file.Sha256) { throw "Gemma SHA-256 failed: $($file.Name)." }
    }
}

function Get-BoardStatus {
    try {
        return Invoke-RestMethod -Uri "http://127.0.0.1:$ForwardPort/api/status" -TimeoutSec 4
    } catch {
        return $null
    }
}

function Wait-ForBoard {
    $deadline = [DateTime]::UtcNow.AddMinutes(5)
    $selector = [regex]::Escape($Device)
    do {
        $state = @(& $Adb -s $Device get-state 2>$null)
        if ($LASTEXITCODE -eq 0 -and ($state -join "").Trim() -eq 'device') { return }

        $targets = @(& $Adb devices | Where-Object {
            $_ -match '^\S+\s+(device|offline|unauthorized|recovery|sideload)\s*$'
        })
        if ($targets.Count -eq 1 -and $targets[0] -match "^$selector\s+offline\s*$") {
            $null = & $Adb reconnect offline 2>$null
        }
        Start-Sleep -Seconds 10
    } while ([DateTime]::UtcNow -lt $deadline)
    throw 'The previously authorized USB board did not reconnect before deployment.'
}

function Test-VisionReady($Status) {
    return ($Status.board.vision.ready -eq $true -and $Status.board.vision.model -eq 'Gemma4-E2B' -and
        $Status.board.vision.platform -eq 'S100P' -and $Status.board.asr.ready -eq $true -and
        $Status.board.tts.ready -eq $true)
}

function Save-BoardBootMode {
    $helper = "$BoardProject/deploy/yijian-startup.sh"
    try {
        Write-Host (Invoke-Adb -ArgumentList @('shell', "if test -f '$helper' && systemctl is-enabled --quiet yijian-startup.service; then /bin/bash '$helper' mark-full; fi"))
    } catch {
        Write-Warning 'Full mode is healthy, but its boot preference could not be saved. Check wake readiness.'
    }
}

function Invoke-PhotoSmoke($Status, $SwitchMs) {
    if (-not $PhotoPath) { return }
    Add-Type -AssemblyName System.Net.Http
    $base = "http://127.0.0.1:$ForwardPort"
    $client = [System.Net.Http.HttpClient]::new()
    $client.Timeout = [TimeSpan]::FromSeconds(95)
    $result = [ordered]@{
        ok = $false
        measured_at_utc = [DateTime]::UtcNow.ToString('o')
        fixture_sha256 = (Get-FileHash -LiteralPath $Photo.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        fixture_bytes = $Photo.Length
        readiness = $Status.board
        service_switch_ms = $SwitchMs
        upload_ms = $null
        analysis_ms = $null
        attributes = $null
        model_metrics = $null
        error = $null
    }
    $timer = [Diagnostics.Stopwatch]::StartNew()
    try {
        $multipart = [System.Net.Http.MultipartFormDataContent]::new()
        try {
            $part = [System.Net.Http.StreamContent]::new([IO.File]::OpenRead($Photo.FullName))
            $multipart.Add($part, 'file', 'smoke-photo')
            $upload = $client.PostAsync("$base/api/images", $multipart).GetAwaiter().GetResult()
            try {
                $result.upload_ms = $timer.ElapsedMilliseconds
                $body = $upload.Content.ReadAsStringAsync().GetAwaiter().GetResult() | ConvertFrom-Json
                if (-not $upload.IsSuccessStatusCode) {
                    throw "Photo upload HTTP $([int]$upload.StatusCode): $($body.detail.message)"
                }
                $imageId = [string]$body.image_id
                if ($imageId -notmatch '^[a-f0-9]{32}$') { throw 'Photo upload did not return a valid image ID.' }
            } finally { $upload.Dispose() }
        } finally { $multipart.Dispose() }

        $timer.Restart()
        $analysis = $client.PostAsync("$base/api/images/$imageId/analyze", $null).GetAwaiter().GetResult()
        try {
            $result.analysis_ms = $timer.ElapsedMilliseconds
            $body = $analysis.Content.ReadAsStringAsync().GetAwaiter().GetResult() | ConvertFrom-Json
            if (-not $analysis.IsSuccessStatusCode) {
                throw "Photo analysis HTTP $([int]$analysis.StatusCode): $($body.detail.message)"
            }
            if ($null -eq $body.attributes) { throw 'Photo analysis did not return garment attributes.' }
            $result.attributes = $body.attributes
            $result.model_metrics = $body.metrics
            $result.ok = $true
        } finally { $analysis.Dispose() }
    } catch {
        $result.error = $_.Exception.Message
    } finally {
        $client.Dispose()
    }

    $tempOutput = "$SmokeOutput.$([Guid]::NewGuid().ToString('N')).tmp"
    [IO.File]::WriteAllText($tempOutput, ($result | ConvertTo-Json -Depth 10), [Text.UTF8Encoding]::new($false))
    Move-Item -LiteralPath $tempOutput -Destination $SmokeOutput -Force
    if (-not $result.ok) {
        throw "Photo smoke failed after deployment committed. The full service remains active. See $SmokeOutput."
    }
    Write-Host "Real-photo smoke completed: $SmokeOutput"
}

$files = @(Get-GemmaManifest)
Wait-ForGemma $files
Wait-ForBoard

$localSocket = "tcp:$ForwardPort"
$remoteSocket = "tcp:$BoardPort"
$forwardPattern = '(?m)^{0}\s+{1}\s+{2}\s*$' -f
    [regex]::Escape($Device), [regex]::Escape($localSocket), [regex]::Escape($remoteSocket)
$forwards = Invoke-Adb -ArgumentList @('forward', '--list')
$ownForward = $false
if ($forwards -notmatch $forwardPattern) {
    $null = Invoke-Adb -ArgumentList @('forward', '--no-rebind', $localSocket, $remoteSocket)
    $ownForward = $true
}

$token = [Guid]::NewGuid().ToString('N').Substring(0, 12)
$switchUnit = "yijian-switch-$token"
$runPath = "/run/$switchUnit"
$gemmaDir = "$BoardCache/gemma4_e2b"
$switchStarted = $false
$committed = $false
$state = ''
try {
    $initialStatus = Get-BoardStatus
    if (Test-VisionReady $initialStatus) {
        Write-Host 'Gemma4-E2B and voice are already ready through ADB.'
        Save-BoardBootMode
        Invoke-PhotoSmoke $initialStatus $null
        return
    }
    $null = Invoke-Adb -ArgumentList @('shell', "mkdir -p '$gemmaDir/model' '$gemmaDir/tokenizer'")
    foreach ($file in $files) {
        $target = "$gemmaDir/$($file.Name)"
        $expected = $file.Sha256
        $existing = Invoke-Adb -ArgumentList @('shell', "if test -f '$target'; then sha256sum '$target'; fi")
        if ($existing -match "^$expected\s") { continue }
        $incoming = "$target.yijian-upload"
        Write-Host "Transferring $($file.Name) over USB."
        $null = Invoke-Adb -ArgumentList @('push', $file.LocalPath, $incoming)
        $verify = "test `$(stat -c %s '$incoming') = '$($file.Length)' && printf '%s  %s\n' '$expected' '$incoming' | sha256sum -c - >/dev/null && mv -T '$incoming' '$target'"
        $null = Invoke-Adb -ArgumentList @('shell', $verify)
    }

    $prepare = "cd '$BoardProject' && env YIJIAN_VENDOR_ARCHIVE='$BoardCache/s100p_virtual_avatar_demo.tar.gz' YIJIAN_DOWNLOAD_DIR='$BoardCache/voice' YIJIAN_WHEELHOUSE='$BoardCache/wheels' YIJIAN_GEMMA_DIR='$gemmaDir' /bin/bash deploy/s100p.sh prepare-gemma"
    Write-Host (Invoke-Adb -ArgumentList @('shell', $prepare))

    $transaction = @'
set -euo pipefail
project=$1 voice=$2 full=$3 stage=$4 gemma=$5 port=$6 timeout=$7
phase() { printf '%s\n' "$1" >"$stage.state.tmp"; mv -T "$stage.state.tmp" "$stage.state"; }
state() { systemctl show "$1.service" -p LoadState --value; }
ready() {
  /usr/bin/python3 -c 'import json,sys,urllib.request; s=json.load(urllib.request.urlopen("http://127.0.0.1:"+sys.argv[1]+"/api/status",timeout=3))["board"]; v=s["vision"]; assert s["asr"]["ready"] and s["tts"]["ready"]; assert sys.argv[2]=="0" or (v["ready"] and v["model"]=="Gemma4-E2B" and v["platform"]=="S100P")' "$port" "$1" 2>/dev/null
}
launch() {
  local unit=$1 mode=$2
  shift 2
  systemd-run --unit="$unit" --collect --working-directory="$project" "$@" /bin/bash "$project/deploy/s100p.sh" "$mode"
}
wait_unloaded() {
  local end=$((SECONDS+8))
  while [[ "$(state "$1")" != not-found ]] && ((SECONDS < end)); do sleep .2; done
  [[ "$(state "$1")" == not-found ]]
}
flags=()
transition=0
rollback() {
  trap - EXIT
  if ((transition)); then
    systemctl stop "$full.service" 2>/dev/null || true
    if { systemctl is-active --quiet "$voice.service" || { wait_unloaded "$voice" && launch "$voice" run-voice "${flags[@]}"; }; }; then
      local recovery=$((SECONDS+20))
      while ! ready 0 && ((SECONDS < recovery)); do sleep .5; done
      if ready 0; then phase rolled_back; else phase rollback_failed; fi
    else
      phase rollback_failed
    fi
  else
    phase rejected
  fi
}
trap rollback EXIT
trap 'exit 1' HUP INT TERM
phase preparing
systemctl is-active --quiet "$voice.service"
[[ "$(systemctl show "$voice.service" -p Transient --value)" == yes ]]
[[ "$(systemctl show "$voice.service" -p WorkingDirectory --value)" == "$project" ]]
command_line="$(systemctl show "$voice.service" -p ExecStart --value)"
[[ "$command_line" =~ deploy/s100p\.sh[[:space:]]run-voice[[:space:]] ]]
[[ "$(state "$full")" == not-found ]]
ready 0
environment="$(systemctl show "$voice.service" -p Environment --value)"
[[ "$environment" != *\"* && "$environment" != *\'* && "$environment" != *\\* ]]
read -ra assignments <<<"$environment"
for assignment in "${assignments[@]}"; do
  [[ "$assignment" =~ ^[A-Za-z_][A-Za-z0-9_]*= ]]
  case "$assignment" in
    YIJIAN_TLS_CERT=?*|YIJIAN_TLS_KEY=?*) exit 1 ;;
  esac
  flags+=("--setenv=$assignment")
done
transition=1
phase switching
systemctl stop "$voice.service"
wait_unloaded "$voice"
launch "$full" run "${flags[@]}" "--setenv=YIJIAN_GEMMA_DIR=$gemma"
deadline=$((SECONDS+timeout))
while ((SECONDS < deadline)); do
  systemctl is-active --quiet "$full.service"
  if ready 1; then
    phase ready
    if [[ -f "$stage.confirm" ]]; then
      transition=0
      phase committed
      rm -f -- "$stage.confirm"
      trap - EXIT
      exit 0
    fi
  fi
  sleep .5
done
exit 1
'@
    $argsForSwitch = @($BoardProject, $VoiceUnit, $FullUnit, $runPath, $gemmaDir, "$BoardPort", "$StartTimeoutSeconds")
    $quotedArgs = ($argsForSwitch | ForEach-Object { Quote-Linux $_ }) -join ' '
    $scriptArg = Quote-Linux ($transaction -replace "`r`n", "`n")
    $launch = "systemd-run --unit='$switchUnit' --collect --property=TimeoutStopSec=45s /bin/bash -c $scriptArg yijian-switch $quotedArgs"
    # Send the script on stdin to preserve quoting and keep the ADB command short.
    $encodedLaunch = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($launch))
    $switchTimer = [Diagnostics.Stopwatch]::StartNew()
    $null = $encodedLaunch | & $Adb -s $Device shell -T "tr -d '\r' | base64 -d | /bin/bash -s"
    if ($LASTEXITCODE -ne 0) { throw 'ADB could not start the board-side transaction.' }
    $switchStarted = $true
    $deadline = [DateTime]::UtcNow.AddSeconds($StartTimeoutSeconds + 12)
    $confirmed = $false
    do {
        $state = (Invoke-Adb -ArgumentList @('shell', "if test -f '$runPath.state'; then cat '$runPath.state'; fi")).Trim()
        if ($state -eq 'ready' -and -not $confirmed -and (Test-VisionReady (Get-BoardStatus))) {
            $null = Invoke-Adb -ArgumentList @('shell', "touch '$runPath.confirm'")
            $confirmed = $true
        }
        if ($state -eq 'committed') {
            $committed = $true
            $status = Get-BoardStatus
            if (-not (Test-VisionReady $status)) {
                throw 'The board committed the service switch, but the final forwarded status check failed.'
            }
            Write-Host "Gemma4-E2B on S100P, ASR and TTS were verified through http://127.0.0.1:$ForwardPort."
            Save-BoardBootMode
            Invoke-PhotoSmoke $status $switchTimer.ElapsedMilliseconds
            return
        }
        if ($state -in @('rejected', 'rolled_back', 'rollback_failed')) {
            throw "Board transaction ended with status $state. Inspect journalctl -u $switchUnit."
        }
        Start-Sleep -Seconds 2
    } while ([DateTime]::UtcNow -lt $deadline)
    throw "Timed out verifying Gemma4-E2B through ADB. Inspect journalctl -u $switchUnit."
} finally {
    if ($switchStarted -and -not $committed -and $state -notin @('rejected', 'rolled_back', 'rollback_failed')) {
        try {
            $null = Invoke-Adb -ArgumentList @('shell', "systemctl stop '$switchUnit.service'")
        } catch {
            Write-Warning 'ADB could not stop the transaction immediately. Its board-side timeout will attempt rollback.'
        }
    }
    if ($ownForward) {
        try {
            if ((Invoke-Adb -ArgumentList @('forward', '--list')) -match $forwardPattern) {
                $null = Invoke-Adb -ArgumentList @('forward', '--remove', $localSocket)
            }
        } catch {
            Write-Warning "Could not release the temporary ADB forward $localSocket."
        }
    }
}
