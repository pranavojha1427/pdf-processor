# Optional Windows installer for extra open-source document engines
# Core suite works without running this script; install these for legacy .doc/.xls/.ppt
# and strict Ghostscript ISO PDF/A conformance.

Write-Host "Installing optional free open-source PDF engines via winget..." -ForegroundColor Cyan

$packages = @(
    @{ Id = "TheDocumentFoundation.LibreOffice"; Name = "LibreOffice (legacy .doc/.xls/.ppt/.odp)" },
    @{ Id = "ArtifexSoftware.Ghostscript"; Name = "Ghostscript (strict PDF/A & compression)" },
    @{ Id = "UB-Mannheim.TesseractOCR"; Name = "Tesseract OCR (multi-language OCR)" }
)

foreach ($pkg in $packages) {
    $ans = Read-Host "Install $($pkg.Name)? [y/N]"
    if ($ans -match "^[yY]") {
        winget install --id $pkg.Id --accept-package-agreements --accept-source-agreements
    }
}

Write-Host "Done! Restart or click 'Re-scan Installed Tools' inside the FreePDF Studio web UI." -ForegroundColor Green
