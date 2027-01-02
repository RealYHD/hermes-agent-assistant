# voice-relay-dev.ps1 — RETIRED launcher (standalone dev relay lane).
#
# The relay no longer runs as a standalone `python -m plugin.relay --port`
# process: it is served in-process by the Hermes webapp host and reached at
# ws(s)://<host>:9119/api/plugins/hermes-relay/transport. Voice-lab settings
# are plain RELAY_* variables that the in-process relay reads from
# ~/.hermes/.env, so this script resolves your provider selection, prepares
# the xAI OAuth token, and prints the .env block to add — instead of starting
# a server that would consume them. It launches nothing and exits 1.

param(
    [string]$Provider = "xai_tts",
    [string]$Model = "",
    [string]$Voice = "",
    [switch]$Stub,
    [switch]$NoCopyLabAuth
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

if ($Stub) {
    $Provider = "stub"
}
if ($Provider -eq "grok" -or $Provider -eq "xai") {
    $Provider = "xai_tts"
}

if (-not $Model) {
    if ($Provider -eq "stub") {
        $Model = "local-tone"
    } elseif ($Provider -eq "xai_tts") {
        $Model = "xai-tts"
    } elseif ($Provider -eq "openai_tts") {
        $Model = "gpt-4o-mini-tts"
    }
}

if (-not $Voice) {
    if ($Provider -eq "stub") {
        $Voice = "sine"
    } elseif ($Provider -eq "xai_tts") {
        $Voice = "eve"
    } elseif ($Provider -eq "openai_tts") {
        $Voice = "coral"
    }
}

# Stage the lab's xAI OAuth token where the relay runtime looks for it —
# still meaningful: the in-process relay reads the same path from .env.
$relayAuth = Join-Path $env:USERPROFILE ".hermes-relay\auth\xai-oauth.json"
$labAuth = Join-Path $repoRoot "voice-lab-runs\auth\xai-oauth.json"
$xaiOAuthLine = ""
if (($Provider -eq "xai_tts" -or $Provider -eq "xai_realtime") -and -not $NoCopyLabAuth) {
    if ((Test-Path $labAuth) -and -not (Test-Path $relayAuth)) {
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $relayAuth) | Out-Null
        Copy-Item -LiteralPath $labAuth -Destination $relayAuth
        Write-Host "Copied lab xAI OAuth token to relay runtime auth: $relayAuth"
    }
    if (Test-Path $relayAuth) {
        $xaiOAuthLine = "RELAY_REALTIME_VOICE_XAI_OAUTH_PATH=$relayAuth"
    }
}

$envLines = @(
    "RELAY_VOICE_OUTPUT_ENABLED=1"
    "RELAY_VOICE_OUTPUT_PROVIDER=$Provider"
    "RELAY_VOICE_OUTPUT_MODEL=$Model"
    "RELAY_VOICE_OUTPUT_VOICE=$Voice"
    "RELAY_VOICE_OUTPUT_SAMPLE_RATE=24000"
    "RELAY_VOICE_OUTPUT_CODEC=pcm"
    "RELAY_VOICE_OUTPUT_OPTIMIZE_LATENCY=1"
    "RELAY_VOICE_OUTPUT_FALLBACK_ENABLED=1"
    "RELAY_REALTIME_VOICE_ENABLED=1"
    "RELAY_REALTIME_VOICE_PROVIDER=xai_realtime"
    "RELAY_REALTIME_VOICE_MODEL=grok-voice-latest"
    "RELAY_REALTIME_VOICE_VOICE=eve"
)
if ($xaiOAuthLine) {
    $envLines += $xaiOAuthLine
}

Write-Host "Voice output relay dev mode — launcher retired"
Write-Host ""
Write-Host "  output provider: $Provider"
Write-Host "  output model:    $Model"
Write-Host "  output voice:    $Voice"
Write-Host "  realtime lab:    xai_realtime / grok-voice-latest / eve"
Write-Host ""
Write-Host "The standalone dev relay is gone: the relay runs in-process under the"
Write-Host "Hermes webapp host and is reached at"
Write-Host "  ws://<host>:9119/api/plugins/hermes-relay/transport"
Write-Host "Voice-lab settings are read from ~/.hermes/.env when the host starts."
Write-Host "Add this block to ~/.hermes/.env:"
Write-Host ""
$envLines | ForEach-Object { Write-Host "  $_" }
Write-Host ""
Write-Host "Then restart the host (systemctl --user restart hermes-dashboard) and use"
Write-Host "the main chat voice overlay. Voice Settings controls /voice/output/*;"
Write-Host "Developer options > Realtime voice lab remains available for isolated"
Write-Host "provider-agent smoke tests."
Write-Host ""
Write-Host "No relay was started (exit 1): the launcher is retired."
exit 1
