#Requires -Version 7
<#
.SYNOPSIS
Install the verified local Chinese dialogue model on the named USB-connected RDK S100P.
.EXAMPLE
.\deploy\windows-usb-dialogue.ps1 -AdbPath "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe" -Device '<serial>' -CacheDir .\vendor\board-cache\dialogue -SmokeText '你好，你叫什么名字？'
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string] $AdbPath,
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9._-]+$')][string] $Device,
    [Parameter(Mandatory)][string] $CacheDir,
    [ValidatePattern('^/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*/dialogue$')]
    [string] $BoardDirectory = '/home/sunrise/yijian-vendor/dialogue',
    [ValidateRange(0, 900)][int] $WaitSeconds = 120,
    [ValidateLength(1, 160)][string] $SmokeText
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$Adb = (Get-Item -LiteralPath $AdbPath).FullName
$Cache = (Resolve-Path -LiteralPath $CacheDir).ProviderPath
if ([IO.Path]::GetFileName($Adb) -ne 'adb.exe' -or $BoardDirectory -match '(?:^|/)\.{1,2}(?:/|$)') {
    throw 'Supply adb.exe and an absolute, normalized Linux dialogue directory.'
}

$artifacts = @(
    @{ Name = 'qwen2.5-0.5b-instruct-q4_k_m.gguf'; Length = 491400032L; Sha = '74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db' },
    @{ Name = 'llama-b5058-bin-ubuntu-arm64.zip'; Length = 26892082L; Sha = '2c40371516d1b10c1a59757bd73839170f0447e191cff57bb256e9f996557889' }
)

function Invoke-Adb([string[]] $Arguments) {
    $output = @(& $Adb -s $Device @Arguments)
    if ($LASTEXITCODE -ne 0) { throw "ADB $($Arguments[0]) failed with exit code $LASTEXITCODE." }
    return ($output -join "`n")
}

foreach ($artifact in $artifacts) {
    $artifact.Local = Join-Path $Cache $artifact.Name
    $local = Get-Item -LiteralPath $artifact.Local
    if ($local.Length -ne $artifact.Length -or
        (Get-FileHash -LiteralPath $artifact.Local -Algorithm SHA256).Hash -ne $artifact.Sha) {
        throw "Verified local artifact mismatch: $($artifact.Name)"
    }
}

$deadline = [DateTime]::UtcNow.AddSeconds($WaitSeconds)
while ($true) {
    $state = & $Adb -s $Device get-state 2>$null
    if ($LASTEXITCODE -eq 0 -and $state -eq 'device') { break }
    if ([DateTime]::UtcNow -ge $deadline) { throw 'The specified USB ADB device did not connect or authorize in time.' }
    Start-Sleep -Seconds 2
}

$identity = Invoke-Adb @('shell', "uname -m; tr -d '\000' </proc/device-tree/model; printf '\n'; grep -E '^(ID|VERSION_ID)=' /etc/os-release; id -u")
if ($identity -notmatch '(?m)^aarch64\s*$' -or $identity -notmatch '(?m)^.*\bRDK S100P\b.*$' -or
    $identity -notmatch '(?m)^ID="?ubuntu"?\s*$' -or $identity -notmatch '(?m)^VERSION_ID="?22\.04"?\s*$' -or
    $identity -notmatch '(?m)^0\s*$') {
    throw 'ADB target is not the expected rooted RDK S100P running Ubuntu 22.04 AArch64.'
}

$null = Invoke-Adb @('shell', "test `$(realpath -m '$BoardDirectory') = '$BoardDirectory' && mkdir -p '$BoardDirectory'")
foreach ($artifact in $artifacts) {
    $target = "$BoardDirectory/$($artifact.Name)"
    $expected = $artifact.Sha
    $length = $artifact.Length
    $verified = "test -f '$target' && test `$(stat -c %s '$target') = '$length' && printf '%s  %s\n' '$expected' '$target' | sha256sum -c - >/dev/null"
    $present = Invoke-Adb @('shell', "if $verified; then printf verified; fi")
    if ($present -eq 'verified') { continue }

    # Stage beside the destination, then check the copied bytes before an atomic rename.
    $incoming = "$target.usb-part"
    Write-Host "Transferring $($artifact.Name)"
    $null = Invoke-Adb @('push', $artifact.Local, $incoming)
    $verification = "test `$(stat -c %s '$incoming') = '$length' && printf '%s  %s\n' '$expected' '$incoming' | sha256sum -c - >/dev/null && mv -T '$incoming' '$target'"
    $null = Invoke-Adb @('shell', $verification)
}

$smoke = if ($SmokeText) { [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($SmokeText)) } else { '-' }
$launch = @'
set -euo pipefail
root=$1
smoke=$2
runtime="$root/runtime-b5058"
server="$runtime/llama-server"
model="$root/qwen2.5-0.5b-instruct-q4_k_m.gguf"
unit=yijian-dialogue

python3 - "$root" "$runtime" <<'PY'
import hashlib
import os
from pathlib import Path
import tempfile
import sys
import zipfile

root, runtime = map(Path, sys.argv[1:])
names = ('llama-server', 'libllama.so', 'libggml.so', 'libggml-base.so', 'libggml-cpu.so', 'libggml-rpc.so')
with zipfile.ZipFile(root / 'llama-b5058-bin-ubuntu-arm64.zip') as source:
    binaries = {name: source.read(f'build/bin/{name}') for name in names}
if runtime.exists():
    for name, data in binaries.items():
        path = runtime / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).digest() != hashlib.sha256(data).digest():
            sys.exit(f'Existing dialogue runtime differs from the verified archive: {path}')
else:
    stage = Path(tempfile.mkdtemp(prefix='.runtime-b5058.', dir=root))
    for name, data in binaries.items():
        (stage / name).write_bytes(data)
    (stage / 'llama-server').chmod(0o755)
    os.rename(stage, runtime)
PY
linkage="$(LD_LIBRARY_PATH="$runtime" ldd "$server")"
if [[ "$linkage" == *'not found'* ]]; then printf '%s\n' "$linkage" >&2; exit 1; fi

started=0
cleanup() {
  if ((started)); then systemctl stop "$unit.service" || true; fi
}
trap cleanup EXIT
if systemctl is-active --quiet "$unit.service"; then
  command_line="$(systemctl show "$unit.service" -p ExecStart --value)"
  if [[ "$command_line" != *"path=$server ;"* || "$command_line" != *'--host 127.0.0.1 --port 18096 '* ]]; then
    echo 'An unrelated yijian-dialogue service is active.' >&2
    exit 1
  fi
else
  if [[ "$(systemctl show "$unit.service" -p LoadState --value)" != not-found ]]; then
    echo 'An existing yijian-dialogue unit needs inspection.' >&2
    exit 1
  fi
  python3 - <<'PY'
import socket
with socket.socket() as s:
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(('127.0.0.1', 18096))
    s.listen(1)
PY
  systemd-run --unit="$unit" --collect --working-directory="$runtime" \
    "--setenv=LD_LIBRARY_PATH=$runtime" "$server" \
    --model "$model" --alias qwen-local --host 127.0.0.1 --port 18096 --ctx-size 2048 \
    --parallel 1 --threads 4 --threads-batch 4 --batch-size 256 --ubatch-size 128 --n-gpu-layers 0 --no-webui
  started=1
fi

python3 - <<'PY'
import json
import time
import urllib.error
import urllib.request

began = time.monotonic()
while time.monotonic() - began < 90:
    try:
        with urllib.request.urlopen('http://127.0.0.1:18096/health', timeout=2) as response:
            if json.load(response).get('status') != 'ok':
                raise ValueError('Model warming up.')
        with urllib.request.urlopen('http://127.0.0.1:18096/v1/models', timeout=2) as response:
            models = json.load(response)
        if models['data'][0]['id'] != 'qwen-local':
            raise SystemExit('Unexpected model alias on the dialogue endpoint.')
        print(json.dumps({'health':'ok','model':'qwen-local','loopback_port':18096,
                          'health_wait_ms':round((time.monotonic()-began)*1000)}))
        break
    except (OSError, ValueError, KeyError, IndexError):
        time.sleep(.25)
else:
    raise SystemExit('Timed out waiting for the board dialogue endpoint.')
PY
started=0

if [[ "$smoke" != '-' ]]; then
  python3 - "$smoke" <<'PY'
import base64
import json
import sys
import time
import urllib.request

text = base64.b64decode(sys.argv[1]).decode()
payload = json.dumps({
    'model':'qwen-local', 'max_tokens':64, 'temperature':0.35,
    'messages':[{'role':'system','content':'你叫衣见。用简短自然的中文直接回答。'},
                {'role':'user','content':text}]
}, ensure_ascii=False).encode()
request = urllib.request.Request('http://127.0.0.1:18096/v1/chat/completions', data=payload,
                                 headers={'Content-Type':'application/json'})
began = time.monotonic()
with urllib.request.urlopen(request, timeout=60) as response:
    result = json.load(response)
answer = result['choices'][0]['message']['content'].strip()
if not answer:
    raise SystemExit('Dialogue health passed, but text smoke returned no content.')
print(json.dumps({'reply':answer, 'request_ms':round((time.monotonic()-began)*1000,2),
                  'usage':result.get('usage'), 'timings':result.get('timings')}, ensure_ascii=False))
PY
fi
'@

# Transport the launcher over stdin so Windows argument quoting cannot change it.
$command = "/bin/bash -s -- '$BoardDirectory' '$smoke'"
$encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($launch -replace "`r`n", "`n")))
$encoded | & $Adb -s $Device shell -T "tr -d '\r' | base64 -d | $command"
if ($LASTEXITCODE -ne 0) { throw 'Board dialogue deployment or optional text smoke failed.' }
