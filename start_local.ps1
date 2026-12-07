# FELTUS Implementation Workspace - local startup (no credentials saved to disk)
Set-Location $PSScriptRoot
Write-Host "FELTUS LABS - Implementation Workspace" -ForegroundColor Magenta
Write-Host "Enter separate login passwords for Kym and Micah. Nothing is written to disk."
$owner = Read-Host "Owner login password" -AsSecureString
$client = Read-Host "Client login password" -AsSecureString
$env:OWNER_PASSWORD = [System.Net.NetworkCredential]::new("", $owner).Password
$env:CLIENT_PASSWORD = [System.Net.NetworkCredential]::new("", $client).Password
Write-Host "Resend can email signature verification codes after the sending domain is verified."
$useResend = Read-Host "Configure Resend for this session? (Y/N)"
if ($useResend -match '^[Yy]') {
    $sender = Read-Host "Verified Resend sender address (example: notifications@feltuslabs.com)"
    $apiSecret = Read-Host "Enter newly rotated Resend API key" -AsSecureString
    $env:RESEND_API_KEY = [System.Net.NetworkCredential]::new("", $apiSecret).Password
    $env:RESEND_FROM = "FELTUS LABS <$sender>"
}
Write-Host "Launching at http://127.0.0.1:8080" -ForegroundColor Green
py server.py
