#Requires -Version 7
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string] $AdbPath,
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9._-]+$')][string] $Device,
    [Parameter(Mandatory)][string] $CacheDir,
    [switch] $ReadyOnly,
    [ValidateRange(8, 128)][int] $ChunkMiB = 64,
    [ValidateRange(10, 600)][int] $ReconnectSeconds = 90
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$adb = (Get-Item -LiteralPath $AdbPath).FullName
$cache = (Resolve-Path -LiteralPath $CacheDir).ProviderPath
$board = '/home/sunrise/yijian-vendor/minicpm-omni/weights'

# OpenBMB MiniCPM-o-4_5-gguf revision 47eeee5b877167846601d816a192f9a2ee62fc25.
$artifacts = @(
    '5026714400 1237a97ee081b8abebc47aa7dad565701e8f5f904cdc92f6723ac4281bbc0932 MiniCPM-o-4_5-Q4_K_M.gguf'
    '660167904 d5b188ac7feaf98e17175c3f9bd14bf269301bfd187439fdaa3e3a494fc32ef7 audio/MiniCPM-o-4_5-audio-F16.gguf'
    '151339008 7f8d265da594eaf5e1de2db8f5f1867dbcb0bb75ef5878fadf2952347116f4d0 token2wav-gguf/encoder.gguf'
    '13663328 c67611aa7d02500fe395a7798bf0bfdfb55c74d37ba93934ca74d82b4e63f78d token2wav-gguf/flow_extra.gguf'
    '458250240 eda6069f3edeb5dd3a87fbf2aedb2ddd1b46f3273926c4fcf09b24476a39cab8 token2wav-gguf/flow_matching.gguf'
    '83242816 1b8b3bf5d8d3066aeee4324fdcdd41aefce170d0ee907645858de408d82835c2 token2wav-gguf/hifigan2.gguf'
    '211613152 81fe6f541ebe0b67db06a1e395df928da47991dc9637c2cf47d6c59d5b979f2c token2wav-gguf/prompt_cache.gguf'
    '14948640 4b1b5b377358a5e594a304ff6ea5d52df606a9ba7d886c4299d232f0c67dd1fd tts/MiniCPM-o-4_5-projector-F16.gguf'
    '1157244416 c7be3748a863dd6966ae7eed42600b7f41ca67affb03729ff245247f0e5ea088 tts/MiniCPM-o-4_5-tts-F16.gguf'
    '1095113184 1453678cc4e4fe18de241952962e234f265cb8dda780773526103ab8ba82f421 vision/MiniCPM-o-4_5-vision-F16.gguf'
) | ForEach-Object {
    $length, $digest, $name = $_ -split ' ', 3
    [PSCustomObject]@{ Name = $name; Length = [long]$length; Sha256 = $digest; Local = Join-Path $cache $name }
}

function Invoke-Adb([string[]] $Arguments, [int] $TimeoutSeconds) {
    $startInfo = [Diagnostics.ProcessStartInfo]::new($adb)
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true
    foreach ($argument in (@('-s', $Device) + $Arguments)) {
        $startInfo.ArgumentList.Add($argument)
    }
    $process = [Diagnostics.Process]::Start($startInfo)
    try {
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
            if (-not $process.HasExited) { $process.Kill() }
            throw "ADB $($Arguments[0]) exceeded $TimeoutSeconds seconds."
        }
        $output = $stdout.GetAwaiter().GetResult()
        $diagnostics = $stderr.GetAwaiter().GetResult().Trim()
        if ($process.ExitCode -ne 0) {
            throw "ADB $($Arguments[0]) exited $($process.ExitCode). $diagnostics"
        }
        return [PSCustomObject]@{ Output = $output; Diagnostics = $diagnostics }
    } finally {
        $process.Dispose()
    }
}

function Invoke-Board([string] $Command, [int] $TimeoutSeconds = 30) {
    # The RDK's legacy ADB shell can return 0 after a failing remote command.
    $marker = "YIJIAN_MINICPM_OK_$([Guid]::NewGuid().ToString('N'))"
    $response = Invoke-Adb @('shell', "( $Command ) && printf '\n%s\n' '$marker'") $TimeoutSeconds
    $lines = @(($response.Output -replace "`r", '').Trim() -split "`n")
    if ($lines[-1] -cne $marker) {
        throw "Board command did not confirm success. $($response.Diagnostics) $($response.Output.Trim())"
    }
    return (($lines | Select-Object -SkipLast 1) -join "`n").TrimEnd()
}

$getIdentity = @'
uname -m && tr -d '\000' </proc/device-tree/model && printf '\n' && id -u
'@

function Wait-ForBoard {
    $deadline = [DateTime]::UtcNow.AddSeconds($ReconnectSeconds)
    do {
        try {
            $identity = Invoke-Board $getIdentity 5
            break
        } catch {
            if ([DateTime]::UtcNow -ge $deadline) { throw }
            Start-Sleep -Seconds 2
        }
    } while ($true)
    if (($identity -split '\r?\n') -join '|' -cne 'aarch64|D-Robotics RDK S100P V1P1|0') {
        throw 'ADB target is not the expected rooted RDK S100P.'
    }
}

function Invoke-BoardWithReconnect([string] $Command, [int] $TimeoutSeconds = 30) {
    try {
        return Invoke-Board $Command $TimeoutSeconds
    } catch {
        Wait-ForBoard
        return Invoke-Board $Command $TimeoutSeconds
    }
}

function Invoke-ArtifactCommand(
    [object] $Artifact, [string] $Operation, [string] $ChunkVariables = '', [int] $TimeoutSeconds = 30
) {
    $target = "$board/$($Artifact.Name)"
    $setup = "target='$target'; size='$($Artifact.Length)'; digest='$($Artifact.Sha256)'; part='$target.usb-resume'; journal='$target.usb-resume.offset'; chunk='$target.usb-chunk-$transferId'; $ChunkVariables"
    $script = @'
set -eu
regular_or_missing() { test ! -L "$1" && { test ! -e "$1" || test -f "$1"; }; }
verify_file() {
    test -f "$1" && test "$(stat -c %s -- "$1")" = "$2" &&
        printf '%s  %s\n' "$3" "$1" | nice -n 19 sha256sum --check --status
}
committed_offset() {
    if test ! -e "$journal"; then printf '0'; return; fi
    read -r saved_digest offset <"$journal" || return 1
    case "$offset" in ''|*[!0-9]*) return 1;; esac
    test "$saved_digest" = "$digest" && test -f "$part" &&
        test "$offset" -le "$size" && test "$offset" -le "$(stat -c %s -- "$part")" || return 1
    printf '%s' "$offset"
}
test "$(realpath -m -- "${target%/*}")" = "${target%/*}"
regular_or_missing "$target"
regular_or_missing "$part"
regular_or_missing "$journal"
regular_or_missing "$journal.new"
regular_or_missing "$chunk"
'@
    $body = "$setup`n$script`n$Operation"
    $literal = "'" + $body.Replace("'", "'\''") + "'"
    return Invoke-Board "flock -x '$board/.usb-transfer.lock' sh -c $literal" $TimeoutSeconds
}

$readState = @'
if verify_file "$target" "$size" "$digest"; then
    printf 'verified\n'
else
    offset=$(committed_offset)
    printf 'offset=%s\n' "$offset"
fi
'@
$readOffset = @'
offset=$(committed_offset)
printf 'offset=%s\n' "$offset"
'@
$appendChunk = @'
offset=$(committed_offset)
if test "$offset" -ne "$start"; then
    printf 'offset=%s\n' "$offset"
    exit 0
fi
verify_file "$chunk" "$chunk_size" "$chunk_digest"
truncate -s "$start" -- "$part"
cat -- "$chunk" >>"$part"
test "$(stat -c %s -- "$part")" = "$end"
sync -d -- "$part"
printf '%s %s\n' "$digest" "$end" >"$journal.new"
sync -d -- "$journal.new"
mv -T -- "$journal.new" "$journal"
rm -- "$chunk"
printf 'offset=%s\n' "$end"
'@
$promote = @'
if ! verify_file "$target" "$size" "$digest"; then
    test "$(committed_offset)" = "$size"
    verify_file "$part" "$size" "$digest"
    inode=$(stat -c '%d:%i:%s' -- "$part")
    mv -T -- "$part" "$target"
    test "$(stat -c '%d:%i:%s' -- "$target")" = "$inode"
fi
rm -f -- "$journal" "$journal.new" "$chunk"
sync -f -- "${target%/*}"
printf 'verified\n'
'@

function ConvertFrom-Offset([string] $Response, [long] $Length) {
    if ($Response -notmatch '^offset=([0-9]+)$' -or [long]$Matches[1] -gt $Length) {
        throw "Invalid board transfer offset: '$Response'."
    }
    return [long]$Matches[1]
}

function Write-Chunk([IO.FileStream] $Source, [long] $Offset, [long] $Length, [string] $Destination) {
    $Source.Position = $Offset
    $file = [IO.File]::Open($Destination, 'Create', 'Write', 'None')
    try {
        $remaining = $Length
        while ($remaining -gt 0) {
            $read = $Source.Read($buffer, 0, [int][Math]::Min($remaining, $buffer.Length))
            if ($read -eq 0) { throw 'A verified local weight ended unexpectedly.' }
            $file.Write($buffer, 0, $read)
            $remaining -= $read
        }
    } finally {
        $file.Dispose()
    }
}

function Send-Artifact([object] $Artifact, [IO.FileStream] $Source) {
    try {
        $state = Invoke-ArtifactCommand $Artifact $readState -TimeoutSeconds 600
    } catch {
        Wait-ForBoard
        $state = Invoke-ArtifactCommand $Artifact $readState -TimeoutSeconds 600
    }
    if ($state -ceq 'verified') {
        Write-Output "Already verified $($Artifact.Name)"
        return
    }
    $offset = ConvertFrom-Offset $state $Artifact.Length
    Write-Output "Staging $($Artifact.Name) from byte $offset of $($Artifact.Length)"
    while ($offset -lt $Artifact.Length) {
        $length = [Math]::Min([long]$ChunkMiB * 1MB, $Artifact.Length - $offset)
        $end = $offset + $length
        Write-Chunk $Source $offset $length $localChunk
        $digest = (Get-FileHash -LiteralPath $localChunk -Algorithm SHA256).Hash.ToLowerInvariant()
        $variables = "start='$offset'; end='$end'; chunk_size='$length'; chunk_digest='$digest';"
        $remoteChunk = "$board/$($Artifact.Name).usb-chunk-$transferId"
        for ($attempt = 1; $attempt -le 4; $attempt++) {
            try {
                $null = Invoke-Adb @('push', $localChunk, $remoteChunk) 360
                $response = Invoke-ArtifactCommand $Artifact $appendChunk $variables 180
            } catch {
                Write-Warning "Chunk transfer interrupted at byte ${offset}. $($_.Exception.Message)"
                Wait-ForBoard
                $response = Invoke-ArtifactCommand $Artifact $readOffset
            }
            $actual = ConvertFrom-Offset $response $Artifact.Length
            if ($actual -eq $end) { break }
            if ($actual -ne $offset -or $attempt -eq 4) {
                throw "Unexpected or unchanged offset $actual for $($Artifact.Name). Expected $end."
            }
        }
        $offset = $end
        Write-Output "Committed $offset/$($Artifact.Length) bytes for $($Artifact.Name)"
    }
    try {
        $result = Invoke-ArtifactCommand $Artifact $promote -TimeoutSeconds 900
    } catch {
        Wait-ForBoard
        $result = Invoke-ArtifactCommand $Artifact $promote -TimeoutSeconds 900
    }
    if ($result -cne 'verified') { throw "Final board verification missing for $($Artifact.Name)." }
    Write-Output "Verified $($Artifact.Name) on the board"
}

if ([IO.Path]::GetFileName($adb) -ne 'adb.exe') { throw 'Supply the path to adb.exe.' }
$streams = @{}
$buffer = [byte[]]::new(1MB)
$transferId = [Guid]::NewGuid().ToString('N')
$localSpool = Join-Path ([IO.Path]::GetTempPath()) "yijian-minicpm-$transferId"
$localChunk = Join-Path $localSpool 'chunk.bin'
$mutex = [Threading.Mutex]::new($false, "Local\YijianMiniCpmUsb-$Device")
$acquired = $false
try {
    try { $acquired = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $acquired = $true }
    if (-not $acquired) { throw 'Another MiniCPM uploader is already using this Windows ADB target.' }
    $selected = @(foreach ($artifact in $artifacts) {
        if ($ReadyOnly -and -not (Test-Path -LiteralPath $artifact.Local -PathType Leaf)) { continue }
        $stream = [IO.File]::Open($artifact.Local, 'Open', 'Read', 'Read')
        $streams[$artifact.Name] = $stream
        if ($stream.Length -ne $artifact.Length -or (Get-FileHash -InputStream $stream -Algorithm SHA256).Hash -ne $artifact.Sha256) {
            throw "Pinned weight mismatch: $($artifact.Name)"
        }
        $artifact
    })
    if ($selected.Count -eq 0) {
        Write-Output 'No fully downloaded MiniCPM-o files were found. No board transfer was attempted.'
        return
    }
    $null = [IO.Directory]::CreateDirectory($localSpool)
    Wait-ForBoard
    $setup = @'
set -eu
test "$(realpath -m -- "$root")" = "$root"
mkdir -p -- "$root"
for name in audio vision tts token2wav-gguf; do
    directory="$root/$name"
    test "$(realpath -m -- "$directory")" = "$directory"
    mkdir -p -- "$directory"
done
test ! -L "$root/.usb-transfer.lock"
test ! -e "$root/.usb-transfer.lock" || test -f "$root/.usb-transfer.lock"
'@
    # Run the guarded setup in its own shell so the outer marker's && cannot suppress errexit.
    $setupBody = "root='$board'; $setup"
    $setupLiteral = "'" + $setupBody.Replace("'", "'\''") + "'"
    $null = Invoke-BoardWithReconnect "sh -c $setupLiteral"
    foreach ($artifact in $selected) { Send-Artifact $artifact $streams[$artifact.Name] }
    Write-Output "Verified $($selected.Count) of $($artifacts.Count) pinned MiniCPM-o 4.5 model files on the board at $board."
} finally {
    foreach ($stream in $streams.Values) { $stream.Dispose() }
    if ([IO.Directory]::Exists($localSpool)) {
        [IO.File]::Delete($localChunk)
        [IO.Directory]::Delete($localSpool)
    }
    if ($acquired) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
