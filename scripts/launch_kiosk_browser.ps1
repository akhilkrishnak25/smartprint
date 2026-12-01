# Launch Microsoft Edge in locked-down Kiosk Full-Screen Mode (Public Customer View)
$KioskUrl = "http://127.0.0.1:8000/"
$EdgePath = "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"
if (-not (Test-Path $EdgePath)) {
    $EdgePath = "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe"
}

if (-not (Test-Path $EdgePath)) {
    Write-Error "Microsoft Edge not found. Install Edge or update script for Chrome --kiosk."
}

Start-Process -FilePath $EdgePath -ArgumentList @(
    "--kiosk", $KioskUrl,
    "--edge-kiosk-type=fullscreen",
    "--no-first-run",
    "--disable-features=TranslateUI",
    "--disable-pinch",
    "--overscroll-history-navigation=0",
    "--inprivate"
)
