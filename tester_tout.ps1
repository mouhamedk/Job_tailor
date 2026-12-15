# Test complet en UNE commande (PowerShell) — JobTailor (Mamadou).
# Usage (depuis ce dossier) :
#   .\tester_tout.ps1            -> mode RAPIDE : tests + consolidation hors ligne + CV + lettre + filtres (~3 s, sans Internet)
#   .\tester_tout.ps1 -Complet   -> mode COMPLET : PURGE totale (data/ + cache/) puis recollecte live sur les 5 sites
#   Depuis cmd.exe : utilisez simplement `tester_tout.bat` (ou `tester_tout`).
param([switch]$Complet)

$ErrorActionPreference = "Continue"
Set-Location -Path $PSScriptRoot
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$py = "python"
$echecs = 0
$bilan = New-Object System.Collections.Generic.List[string]

function Etape($titre) { Write-Host "`n############ $titre ############" -ForegroundColor Cyan }
function Verifie($code, $nom) {
    if ($code -ne 0) {
        Write-Host "  >>> ECHEC : $nom (code $code)" -ForegroundColor Red
        $script:echecs++
        $script:bilan.Add("[ECHEC] $nom (code $code)")
    } else {
        Write-Host "  >>> OK : $nom" -ForegroundColor Green
        $script:bilan.Add("[OK]    $nom")
    }
}

Etape "1/5 Tests unitaires hors ligne"
& $py -m unittest discover -s . -p "test_*.py"
Verifie $LASTEXITCODE "Tests unitaires"

if ($Complet) {
    Etape "2/5 PURGE + collecte live sur les 5 sources (sans cache)"
    & $py -u poc_guichet_cnp_v2.py --purger --collecte-complete --sans-cache --html --format-commun --nouveautes
    Verifie $LASTEXITCODE "Purge + collecte live"
} else {
    Etape "2/5 Consolidation hors ligne + nouveautes + nettoyage cache (aucune purge)"
    & $py -u poc_guichet_cnp_v2.py --consolider-data --html --format-commun --nouveautes --nettoyer-cache
    Verifie $LASTEXITCODE "Consolidation hors ligne"
}

Etape "3/5 Verification automatique des resultats (PASS / FAIL)"
& $py poc_guichet_cnp_v2.py --verifier
Verifie $LASTEXITCODE "Verification --verifier"

Etape "4/5 Filtrage hors ligne (stages TI + Python en Capitale-Nationale)"
& $py poc_guichet_cnp_v2.py --filtrer --stages --top 3
& $py poc_guichet_cnp_v2.py --filtrer --region Capitale-Nationale --techno Python --top 3
Verifie $LASTEXITCODE "Filtrage multicritere"

Etape "5/5 Assistant de candidature : CV + lettre"
& $py poc_guichet_cnp_v2.py --cv cv_etudiant_dec_exemple.txt --lettre lettre_motivation_exemple.txt --top 3
Verifie $LASTEXITCODE "Assistant CV + lettre"

Write-Host "`n================================================================================" -ForegroundColor Cyan
Write-Host " BILAN SYNTHETIQUE DES TESTS JOBTAILOR" -ForegroundColor Cyan
Write-Host "================================================================================" -ForegroundColor Cyan
foreach ($ligne in $bilan) {
    if ($ligne.StartsWith("[OK]")) { Write-Host "  $ligne" -ForegroundColor Green }
    else { Write-Host "  $ligne" -ForegroundColor Red }
}
if (Test-Path "data\rapport_collecte.json") {
    $rep = Get-Content "data\rapport_collecte.json" -Raw -Encoding UTF8 | ConvertFrom-Json
    Write-Host ("  Jeu actif : {0} offres TI 2026 uniques ({1} vraies descriptions, {2} avec technos)" -f $rep.total_offres_unifiees_ti, $rep.offres_avec_description_complete, $rep.offres_avec_competences_detectees) -ForegroundColor Gray
}
if ($echecs -eq 0) {
    Write-Host "=== TOUT EST OK : 5 etapes validees ===" -ForegroundColor Green
} else {
    Write-Host "=== $echecs ETAPE(S) EN ECHEC ===" -ForegroundColor Red
    exit 1
}
