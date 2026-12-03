[CmdletBinding(SupportsShouldProcess)]
param(
  [Parameter(Mandatory)]
  [ValidatePattern('^patient-monitoring-[A-Za-z0-9-]+$')]
  [string]$StackName,
  [string]$Profile
)

$ErrorActionPreference = 'Stop'
$frontend = Join-Path (Split-Path -Parent $PSScriptRoot) 'frontend'
$profileArgs = @()
if ($Profile) { $profileArgs = @('--profile', $Profile) }

function Invoke-ReleaseAws {
  param([string[]]$Command)
  $result = & aws @Command @profileArgs --region us-east-1 --no-cli-pager
  if ($LASTEXITCODE -ne 0) { throw "AWS CLI operation $($Command[0]) $($Command[1]) failed." }
  $result
}

if (!$PSCmdlet.ShouldProcess($StackName, 'Build and publish the dashboard')) { return }

$stackOutputs = Invoke-ReleaseAws @('cloudformation', 'describe-stacks', '--stack-name', $StackName,
  '--query', 'Stacks[0].Outputs', '--output', 'json') | ConvertFrom-Json
$outputs = @{}
foreach ($entry in $stackOutputs) { $outputs[$entry.OutputKey] = $entry.OutputValue }
$settings = @{
  VITE_API_BASE_URL = $outputs['ApiBaseUrl']
  VITE_COGNITO_USER_POOL_ID = $outputs['CognitoUserPoolId']
  VITE_COGNITO_USER_POOL_CLIENT_ID = $outputs['CognitoUserPoolClientId']
}
foreach ($key in $settings.Keys) {
  if ([string]::IsNullOrWhiteSpace($settings[$key])) { throw "The stack has no value for $key." }
}
if (!$outputs['FrontendDistributionDomainName']) { throw 'The stack has no frontend domain output.' }

$resources = Invoke-ReleaseAws @('cloudformation', 'list-stack-resources', '--stack-name', $StackName,
  '--query', 'StackResourceSummaries', '--output', 'json') | ConvertFrom-Json
$bucket = ($resources | Where-Object LogicalResourceId -eq 'FrontendBucket').PhysicalResourceId
$distribution = ($resources | Where-Object LogicalResourceId -eq 'FrontendDistribution').PhysicalResourceId
$api = ($resources | Where-Object LogicalResourceId -eq 'HttpApi').PhysicalResourceId
if (!$bucket -or !$distribution -or !$api) { throw 'The stack is missing a dashboard resource.' }

$routes = Invoke-ReleaseAws @('apigatewayv2', 'get-routes', '--api-id', $api,
  '--query', 'Items', '--output', 'json') | ConvertFrom-Json
$authorization = @{}
foreach ($route in $routes) { $authorization[$route.RouteKey] = $route.AuthorizationType }
foreach ($route in 'GET /patients', 'GET /patients/{patient_id}/readings', 'GET /alerts', 'PATCH /alerts/{alert_id}') {
  if ($authorization[$route] -ne 'JWT') { throw "Deploy Cognito route protection for $route before publishing." }
}
if ($authorization['POST /readings'] -ne 'AWS_IAM') { throw 'Deploy IAM protection for ingestion before publishing.' }
$cors = Invoke-ReleaseAws @('apigatewayv2', 'get-api', '--api-id', $api,
  '--query', 'CorsConfiguration', '--output', 'json') | ConvertFrom-Json
$siteUrl = "https://$($outputs['FrontendDistributionDomainName'])"
if (@($cors.AllowOrigins).Count -ne 1 -or $cors.AllowOrigins[0] -ne $siteUrl -or
    $cors.AllowMethods -notcontains 'GET' -or $cors.AllowMethods -notcontains 'PATCH' -or
    $cors.AllowHeaders -notcontains 'authorization' -or $cors.AllowHeaders -notcontains 'content-type') {
  throw 'Deploy the CloudFront-only dashboard CORS settings before publishing.'
}

$previous = @{}
Push-Location $frontend
try {
  foreach ($key in $settings.Keys) {
    $previous[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
    [Environment]::SetEnvironmentVariable($key, $settings[$key], 'Process')
  }
  npm.cmd ci
  if ($LASTEXITCODE -ne 0) { throw 'Frontend dependency installation failed.' }
  npm.cmd run build
  if ($LASTEXITCODE -ne 0) { throw 'The frontend build failed.' }
} finally {
  foreach ($key in $previous.Keys) {
    [Environment]::SetEnvironmentVariable($key, $previous[$key], 'Process')
  }
  Pop-Location
}

$dist = Join-Path $frontend 'dist'
$index = Join-Path $dist 'index.html'
if (!(Test-Path -LiteralPath $index -PathType Leaf)) { throw 'The build did not produce index.html.' }
$destination = "s3://$bucket"
Invoke-ReleaseAws @('s3', 'sync', $dist, $destination, '--exclude', 'index.html',
  '--no-follow-symlinks', '--only-show-errors')
Invoke-ReleaseAws @('s3', 'cp', $index, "$destination/index.html", '--content-type', 'text/html',
  '--cache-control', 'no-cache', '--only-show-errors')
$invalidation = Invoke-ReleaseAws @('cloudfront', 'create-invalidation', '--distribution-id', $distribution,
  '--paths', '/', '/index.html', '--query', 'Invalidation.Id', '--output', 'text')
if (!$invalidation -or $invalidation -eq 'None') { throw 'CloudFront did not return an invalidation ID.' }
Invoke-ReleaseAws @('cloudfront', 'wait', 'invalidation-completed', '--distribution-id', $distribution,
  '--id', $invalidation)
Write-Output "Dashboard available at $siteUrl/"
