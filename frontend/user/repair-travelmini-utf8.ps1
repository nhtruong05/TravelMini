# Repair common UTF-8 mojibake in source files. Run from frontend-new.
# Creates a backup first, never deletes files, and writes only when corruption markers decrease.
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path '.\src').Path
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backupRoot = Join-Path (Get-Location).Path "src-backup-encoding-$stamp"
New-Item -ItemType Directory -Path $backupRoot | Out-Null

# CP1252 punctuation mapping: displayed Unicode character -> original byte.
$specialBytes = @{}
$specialBytes.Add([char]0x20AC, [byte]0x80)
$specialBytes.Add([char]0x201A, [byte]0x82)
$specialBytes.Add([char]0x0192, [byte]0x83)
$specialBytes.Add([char]0x201E, [byte]0x84)
$specialBytes.Add([char]0x2026, [byte]0x85)
$specialBytes.Add([char]0x2020, [byte]0x86)
$specialBytes.Add([char]0x2021, [byte]0x87)
$specialBytes.Add([char]0x02C6, [byte]0x88)
$specialBytes.Add([char]0x2030, [byte]0x89)
$specialBytes.Add([char]0x0160, [byte]0x8A)
$specialBytes.Add([char]0x2039, [byte]0x8B)
$specialBytes.Add([char]0x0152, [byte]0x8C)
$specialBytes.Add([char]0x017D, [byte]0x8E)
$specialBytes.Add([char]0x2018, [byte]0x91)
$specialBytes.Add([char]0x2019, [byte]0x92)
$specialBytes.Add([char]0x201C, [byte]0x93)
$specialBytes.Add([char]0x201D, [byte]0x94)
$specialBytes.Add([char]0x2022, [byte]0x95)
$specialBytes.Add([char]0x2013, [byte]0x96)
$specialBytes.Add([char]0x2014, [byte]0x97)
$specialBytes.Add([char]0x02DC, [byte]0x98)
$specialBytes.Add([char]0x2122, [byte]0x99)
$specialBytes.Add([char]0x0161, [byte]0x9A)
$specialBytes.Add([char]0x203A, [byte]0x9B)
$specialBytes.Add([char]0x0153, [byte]0x9C)
$specialBytes.Add([char]0x017E, [byte]0x9E)
$specialBytes.Add([char]0x0178, [byte]0x9F)

$strictUtf8 = [System.Text.UTF8Encoding]::new($false, $true)
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
# Use Unicode escapes so this script remains safe on Windows PowerShell encoding defaults.
$markerPattern = '(\u00C3.|\u00C2.|\u00E1\u00BB|\u00E1\u00BA|\u00C4.|\u00C6.|\u00E2\u20AC|\u00E2\u2020|\u00C3\u00AC|\u00E1\u00BA\u00A3)'

function Get-MarkerCount([string]$value) {
    return [regex]::Matches($value, $script:markerPattern).Count
}

function Convert-Run([string]$run) {
    if ([string]::IsNullOrEmpty($run)) { return $run }
    $list = New-Object 'System.Collections.Generic.List[byte]'
    foreach ($ch in $run.ToCharArray()) {
        $n = [int]$ch
        if ($n -le 255) {
            $list.Add([byte]$n)
        } elseif ($script:specialBytes.ContainsKey([char]$ch)) {
            $list.Add([byte]$script:specialBytes[[char]$ch])
        } else {
            return $run
        }
    }
    try {
        $candidate = $script:strictUtf8.GetString($list.ToArray())
        if ((Get-MarkerCount $candidate) -lt (Get-MarkerCount $run)) { return $candidate }
    } catch { }
    return $run
}

$extensions = @('.js', '.jsx', '.ts', '.tsx', '.css', '.html')
$targets = Get-ChildItem $root -Recurse -File | Where-Object { $extensions -contains $_.Extension.ToLowerInvariant() }
$changed = 0
foreach ($file in $targets) {
    $text = [System.IO.File]::ReadAllText($file.FullName, [System.Text.Encoding]::UTF8)
    if ((Get-MarkerCount $text) -eq 0) { continue }

    $relative = $file.FullName.Substring($root.Length).TrimStart('\','/')
    $backupPath = Join-Path $backupRoot $relative
    $backupDir = Split-Path $backupPath -Parent
    New-Item -ItemType Directory -Path $backupDir -Force | Out-Null
    Copy-Item $file.FullName $backupPath -Force

    # Repair CP1252-compatible runs; real Unicode characters such as emoji remain untouched.
    $repaired = [regex]::Replace($text, '[\u0000-\u00FF\u20AC\u201A\u0192\u201E\u2026\u2020\u2021\u02C6\u2030\u0160\u2039\u0152\u017D\u2018\u2019\u201C\u201D\u2022\u2013\u2014\u02DC\u2122\u0161\u203A\u0153\u017E\u0178]+', {
        param($m) Convert-Run $m.Value
    })

    if ((Get-MarkerCount $repaired) -lt (Get-MarkerCount $text)) {
        [System.IO.File]::WriteAllText($file.FullName, $repaired, $utf8NoBom)
        Write-Host "Repaired: $relative" -ForegroundColor Green
        $changed++
    } else {
        Write-Host "No safe conversion found: $relative" -ForegroundColor Yellow
    }
}
Write-Host "`nFiles repaired: $changed" -ForegroundColor Cyan
Write-Host "Backup folder: $backupRoot" -ForegroundColor Cyan
Write-Host 'No files were deleted. Test the Home page and other routes now.' -ForegroundColor Yellow
