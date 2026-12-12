[CmdletBinding()]
param(
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$Commit
)

$ErrorActionPreference = 'Stop'
$group = 'rg-tradegraph'
$name = 'tradegraph'
$registry = 'tgrafahdev'
$domain = 'www.rafah-dev.com'
$root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path

function Invoke-TradeGraphCommand {
    param([string]$Executable, [string[]]$Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Executable $($Arguments[0]) failed ($LASTEXITCODE)" }
}

$app = Invoke-TradeGraphCommand az @('containerapp','show','-n',$name,'-g',$group,'-o','json','--only-show-errors') |
    ConvertFrom-Json
$binding = $app.properties.configuration.ingress.customDomains |
    Where-Object { $_.name -eq $domain -and $_.bindingType -eq 'SniEnabled' }
if (!$binding.certificateId -or $app.properties.configuration.registries.server -notcontains "$registry.azurecr.io") {
    throw "Check the active Azure subscription and the HTTPS binding for $domain."
}

$tag = if ($Commit) { "$Commit-$env:GITHUB_RUN_ID-$env:GITHUB_RUN_ATTEMPT" } else { [DateTime]::UtcNow.ToString('yyyyMMdd-HHmmss') }
$image = "$registry.azurecr.io/${name}:$tag"
if ($Commit) {
    Invoke-TradeGraphCommand docker @('tag',"${name}:$Commit",$image)
} else {
    Invoke-TradeGraphCommand docker @('build','--platform','linux/amd64','--provenance=false','--tag',$image,$root)
}
Invoke-TradeGraphCommand az @('acr','login','--name',$registry)
Invoke-TradeGraphCommand docker @('push',$image)

# Updating the image retains the existing hostname, certificate, storage and scaling configuration.
$revision = Invoke-TradeGraphCommand az @(
    'containerapp','update','-g',$group,'-n',$name,'--image',$image,
    '--query','properties.latestRevisionName','-o','tsv','--only-show-errors'
)
if (!$revision -or $revision -eq $app.properties.latestRevisionName) { throw 'No new Container Apps revision' }
$expectedHash = (Get-FileHash (Join-Path $root 'knowledge/tradegraph.ttl')).Hash
for ($attempt = 0; $attempt -lt 30; $attempt++) {
    $current = Invoke-TradeGraphCommand az @(
        'containerapp','show','-n',$name,'-g',$group,'--query','properties','-o','json','--only-show-errors'
    ) | ConvertFrom-Json
    if ($current.template.containers[0].image -ne $image) { throw 'Unexpected image in Azure' }
    if ($current.latestReadyRevisionName -eq $revision) {
        $api = "https://$domain/api/v1"
        $health = Invoke-RestMethod "$api/health" -TimeoutSec 90
        $ready = Invoke-RestMethod "$api/ready" -TimeoutSec 60
        $catalog = Invoke-RestMethod "$api/catalog" -TimeoutSec 60
        if ($health.status -ne 'ok' -or $ready.status -ne 'ready' -or
            $health.kb_sha256 -ne $expectedHash -or !$health.persistence.sqlite_enabled -or
            $catalog.demo_enabled -ne $false) { throw 'Public deployment check failed' }
        Write-Output "Deployed $image as $revision to https://$domain"
        return
    }
    Start-Sleep -Seconds 10
}
throw "Revision $revision did not become ready in time."
