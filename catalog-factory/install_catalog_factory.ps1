param(
  [string]$ComfyRoot = "C:\ComfyUI"
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::Tls12

function Write-Step($msg) {
  Write-Host "`n>>> $msg" -ForegroundColor Cyan
}

function Ensure-Dir($dir) {
  if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
}

function Download-WithResume($url, $destPath, [long]$minBytes = 1048576, $label = "") {
  $parent = Split-Path -Parent $destPath
  Ensure-Dir $parent
  if ((Test-Path $destPath) -and ((Get-Item $destPath).Length -ge $minBytes)) {
    $mb = [math]::Round((Get-Item $destPath).Length / 1MB, 1)
    Write-Host "  [ATLANDI] Zaten mevcut ($mb MB): $destPath" -ForegroundColor DarkGreen
    return
  }
  Write-Host "  [INDIRILIYOR] $label -> $destPath" -ForegroundColor Yellow
  & curl.exe -L --fail --retry 5 --retry-delay 3 -C - -o $destPath $url
  if ($LASTEXITCODE -ne 0 -or -not (Test-Path $destPath) -or ((Get-Item $destPath).Length -lt $minBytes)) {
    throw "Dosya indirilemedi veya eksik kaldi: $url"
  }
}

$FactoryDir = $PSScriptRoot
$PortableRoot = Join-Path $ComfyRoot "ComfyUI_windows_portable"
$ComfyApp = Join-Path $PortableRoot "ComfyUI"
$ComfyPy = Join-Path $PortableRoot "python_embeded\python.exe"
$VenvDir = Join-Path $FactoryDir ".venv"
$VenvPy = Join-Path $VenvDir "Scripts\python.exe"

Write-Step "1/5: GPU ve temel araclar kontrol ediliyor..."
$nvsmi = Get-Command "nvidia-smi" -ErrorAction SilentlyContinue
if ($nvsmi) {
  & nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader
} else {
  Write-Warning "nvidia-smi bulunamadi. NVIDIA RTX 5070 Ti suruculerini kontrol edin."
}

Write-Step "2/5: Python ortami (.venv) ve Playwright Chromium kuruluyor..."
$BasePy = $null
if (Test-Path $ComfyPy) {
  $BasePy = $ComfyPy
} else {
  $sysPy = Get-Command "python.exe" -ErrorAction SilentlyContinue
  if ($sysPy -and ($sysPy.Source -notlike "*WindowsApps*")) {
    $BasePy = $sysPy.Source
  }
}

if (-not $BasePy) {
  throw "Gecerli Python bulunamadi! Once Modul 9 kurulumunu (C:\ComfyUI) veya Python 3.11+ yukleyin."
}

if (-not (Test-Path $VenvPy)) {
  Write-Host "  Sanal ortam olusturuluyor: $VenvDir" -ForegroundColor Yellow
  & $BasePy -m pip install --upgrade pip > $null 2>&1
  # Embeded Python icinde venv yoksa dogrudan hedef Python paketlerini kur
  $hasVenv = & $BasePy -c "import venv; print('ok')" 2>$null
  if ($hasVenv -eq "ok") {
    & $BasePy -m venv $VenvDir
    $ActivePy = $VenvPy
  } else {
    Write-Host "  ComfyUI embedded Python dogrudan kullanilacak." -ForegroundColor Gray
    $ActivePy = $BasePy
  }
} else {
  $ActivePy = $VenvPy
}

& $ActivePy -m pip install --upgrade pip
& $ActivePy -m pip install -r (Join-Path $FactoryDir "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "requirements.txt paketleri kurulamadi." }

& $ActivePy -m playwright install chromium
if ($LASTEXITCODE -ne 0) { throw "Playwright Chromium kurulumu basarisiz." }

Write-Step "3/5: Blender 4.x / 5.x kontrol ediliyor..."
$BlenderFound = $null
$blenderCandidates = @(
  (Get-Command "blender.exe" -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue)
) + (Get-ChildItem "C:\Program Files\Blender Foundation\Blender*\blender.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -ExpandProperty FullName)

$BlenderFound = $blenderCandidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if ($BlenderFound) {
  Write-Host "  [TAMAM] Blender bulundu: $BlenderFound" -ForegroundColor DarkGreen
} else {
  $BlenderDir = Join-Path $ComfyRoot "blender"
  Ensure-Dir $BlenderDir
  $BlenderZip = Join-Path $ComfyRoot "blender-4.2.3-windows-x64.zip"
  Write-Host "  Blender kurulu degil. Portable Blender 4.2 LTS indiriliyor..." -ForegroundColor Yellow
  Download-WithResume `
    "https://download.blender.org/release/Blender4.2/blender-4.2.3-windows-x64.zip" `
    $BlenderZip `
    200000000 `
    "Blender 4.2.3 LTS Windows x64 Portable (~320 MB)"
  Expand-Archive -Path $BlenderZip -DestinationPath $BlenderDir -Force
  $extractedExe = Get-ChildItem $BlenderDir -Recurse -Filter "blender.exe" | Select-Object -First 1
  if ($extractedExe) {
    Write-Host "  [TAMAM] Blender kuruldu: $($extractedExe.FullName)" -ForegroundColor DarkGreen
  }
}

Write-Step "4/5: ComfyUI Flux.1 Dev (FP8) & ControlNet Union Pro modelleri kontrol ediliyor..."
if (Test-Path $ComfyApp) {
  $ModelsDir = Join-Path $ComfyApp "models"
  Write-Host "  Not: Modeller yaklasik 24 GB disk alani gerektirir (HuggingFace acik/uyumlu repolar)." -ForegroundColor Gray

  Download-WithResume `
    "https://huggingface.co/Comfy-Org/flux1-dev/resolve/main/flux1-dev-fp8.safetensors" `
    (Join-Path $ModelsDir "checkpoints\flux1-dev-fp8.safetensors") `
    10000000000 `
    "Flux.1 Dev FP8 Checkpoint (~17.2 GB)"

  Download-WithResume `
    "https://huggingface.co/comfyanonymous/flux_text_encoders/resolve/main/clip_l.safetensors" `
    (Join-Path $ModelsDir "clip\clip_l.safetensors") `
    200000000 `
    "CLIP-L Text Encoder (~246 MB)"

  Download-WithResume `
    "https://huggingface.co/comfyanonymous/flux_text_encoders/resolve/main/t5xxl_fp8_e4m3fn.safetensors" `
    (Join-Path $ModelsDir "clip\t5xxl_fp8_e4m3fn.safetensors") `
    4500000000 `
    "T5-XXL FP8 Text Encoder (~4.9 GB)"

  Download-WithResume `
    "https://huggingface.co/InstantX/FLUX.1-dev-Controlnet-Union/resolve/main/diffusion_pytorch_model.safetensors" `
    (Join-Path $ModelsDir "controlnet\InstantX-FLUX.1-dev-Controlnet-Union.safetensors") `
    3000000000 `
    "FLUX.1-dev ControlNet Union (Depth + Canny, ~3.5 GB)"
} else {
  Write-Warning "C:\ComfyUI\ComfyUI_windows_portable bulunamadi. Once Module 9 kurulum sihirbazini calistirip ComfyUI Portable kurun."
}

Write-Step "5/5: Hazirlik dogrulamasi tamamlandi!"
Write-Host "Ornek seri klasoru hazir: $(Join-Path $FactoryDir 'input_series\GKM-101_Ozel-Seri-1')" -ForegroundColor Green
