# Build du bundle autonome sous Windows (étape 2 fenêtrage).
# Produit : dist\IVAO-AIRAC-Builder\
# Usage   : powershell -ExecutionPolicy Bypass -File .\build.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$Venv = ".venv-build"
if (-not (Test-Path "$Venv\Scripts\python.exe")) {
    Write-Host ">>> Création de l'environnement de build ($Venv)…"
    py -m venv $Venv
}

Write-Host ">>> Installation des dépendances (runtime + build)…"
& "$Venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
& "$Venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt -r requirements-build.txt

Write-Host ">>> PyInstaller…"
& "$Venv\Scripts\pyinstaller.exe" --noconfirm airac_builder.spec

$Exe = "dist\IVAO-AIRAC-Builder\IVAO-AIRAC-Builder.exe"
Write-Host ">>> Smoke test du bundle (--check)…"
$env:IVAO_DATA_DIR = Join-Path $env:TEMP "ivao-build-check"
& $Exe --check --port 8765
# Exe fenêtré (sans console) : la sortie standard peut être silencieuse,
# on juge donc sur le code de retour.
if ($LASTEXITCODE -ne 0) { throw "Smoke test --check en échec (code $LASTEXITCODE)" }

Write-Host ""
Write-Host ">>> Création du .zip…"
Compress-Archive -Path dist\IVAO-AIRAC-Builder, GUIDE-INSTALLATION.md -DestinationPath dist\IVAO-AIRAC-Builder-windows.zip -Force

Write-Host "Bundle prêt : dist\IVAO-AIRAC-Builder\"
Write-Host "Lancement : $Exe"
