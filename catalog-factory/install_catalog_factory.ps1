param(
  [string]$ComfyRoot = "C:\ComfyUI",
  [switch]$IncludeComfyFlux
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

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
Set-Location $FactoryDir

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

Write-Step "2/5: Python ortami ve Playwright Chromium kuruluyor..."
$BasePy = $null
$sysPy = Get-Command "python.exe" -ErrorAction SilentlyContinue
if ($sysPy -and ($sysPy.Source -notlike "*WindowsApps*")) {
  $BasePy = $sysPy.Source
} elseif (Test-Path $ComfyPy) {
  $BasePy = $ComfyPy
}

if (-not $BasePy) {
  $EmbedPyDir = Join-Path $ComfyRoot "python311"
  $EmbedPyExe = Join-Path $EmbedPyDir "python.exe"
  if (-not (Test-Path $EmbedPyExe)) {
    Ensure-Dir $EmbedPyDir
    $PyZip = Join-Path $ComfyRoot "python-3.11.9-embed-amd64.zip"
    Download-WithResume "https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip" $PyZip 8000000 "Python 3.11.9 Portable (~10 MB)"
    Expand-Archive -Path $PyZip -DestinationPath $EmbedPyDir -Force
    $pth = Get-ChildItem $EmbedPyDir -Filter "*._pth" | Select-Object -First 1
    if ($pth) {
      (Get-Content $pth.FullName) -replace '#import site', 'import site' | Set-Content $pth.FullName
    }
    $GetPip = Join-Path $EmbedPyDir "get-pip.py"
    Download-WithResume "https://bootstrap.pypa.io/get-pip.py" $GetPip 1000000 "pip kurucusu"
    & $EmbedPyExe $GetPip
  }
  $BasePy = $EmbedPyExe
}

# PowerShell 5.1 'Stop' modunda native stderr ciktisi scripti kesmesin diye probe sirasinda Continue kullan
$prevErrPref = $ErrorActionPreference
$ErrorActionPreference = "Continue"
& $BasePy -c "import venv" 1>$null 2>$null
$hasVenv = ($LASTEXITCODE -eq 0)
& $BasePy -m pip --version 1>$null 2>$null
$hasPip = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = $prevErrPref

if (-not $hasPip) {
  $GetPip = Join-Path $env:TEMP "kcf_get_pip.py"
  Download-WithResume "https://bootstrap.pypa.io/get-pip.py" $GetPip 1000000 "pip kurucusu"
  & $BasePy $GetPip
}

if (-not (Test-Path $VenvPy) -and $hasVenv) {
  Write-Host "  Sanal ortam olusturuluyor: $VenvDir" -ForegroundColor Yellow
  & $BasePy -m venv $VenvDir
}

$ActivePy = if (Test-Path $VenvPy) { $VenvPy } else { $BasePy }
Write-Host "  Kullanilan Python: $ActivePy" -ForegroundColor Gray

$ReqFile = Join-Path $FactoryDir "requirements.txt"
if (-not (Test-Path $ReqFile)) {
  throw "requirements.txt bulunamadi: $ReqFile"
}

& $ActivePy -m pip install --upgrade pip
& $ActivePy -m pip install -r $ReqFile
if ($LASTEXITCODE -ne 0) { throw "requirements.txt paketleri kurulamadi." }

& $ActivePy -m playwright install chromium
if ($LASTEXITCODE -ne 0) { throw "Playwright Chromium kurulumu basarisiz." }

Write-Step "3/5: Blender 4.x / 5.x kontrol ediliyor..."
$blenderCandidates = @(
  (Get-Command "blender.exe" -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue)
) + @(Get-ChildItem "C:\Program Files\Blender Foundation\Blender*\blender.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -ExpandProperty FullName) + @(Get-ChildItem (Join-Path $ComfyRoot "blender") -Recurse -Filter "blender.exe" -ErrorAction SilentlyContinue | Select-Object -ExpandProperty FullName)

$BlenderFound = $blenderCandidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if ($BlenderFound) {
  Write-Host "  [TAMAM] Blender bulundu: $BlenderFound" -ForegroundColor DarkGreen
} else {
  $BlenderDir = Join-Path $ComfyRoot "blender"
  Ensure-Dir $BlenderDir
  $BlenderZip = Join-Path $ComfyRoot "blender-4.2.3-windows-x64.zip"
  Write-Host "  Blender kurulu degil. Portable Blender 4.2.3 LTS indiriliyor..." -ForegroundColor Yellow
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

Write-Step "4/5: Antigravity CLI (agy) ve opsiyonel yerel modeller kontrol ediliyor..."
$agyCmd = Get-Command "agy" -ErrorAction SilentlyContinue
if (-not $agyCmd) {
  $agyCandidates = @(
    (Join-Path $env:USERPROFILE ".antigravity\bin\agy.exe"),
    (Join-Path $env:USERPROFILE ".local\bin\agy.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\antigravity\agy.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Antigravity\agy.exe")
  )
  $foundAgy = $agyCandidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
  if ($foundAgy) {
    Write-Host "  [TAMAM] Antigravity CLI bulundu: $foundAgy" -ForegroundColor DarkGreen
  } else {
    Write-Host "  [INDIRILIYOR] Resmî Antigravity CLI (agy) kuruluyor..." -ForegroundColor Yellow
    try {
      Invoke-RestMethod -Uri "https://antigravity.google/cli/install.ps1" | Invoke-Expression
    } catch {
      Write-Warning "Antigravity CLI otomatik kurulamadi. Lutfen PowerShell'de calistirin: irm https://antigravity.google/cli/install.ps1 | iex"
    }
  }
} else {
  Write-Host "  [TAMAM] Antigravity CLI hazir: $($agyCmd.Source)" -ForegroundColor DarkGreen
}

if (Test-Path $ComfyApp) {
  $upscaleDir = Join-Path $ComfyApp "models\upscale_models"
  New-Item -ItemType Directory -Force -Path $upscaleDir | Out-Null
  $ultraPath = Join-Path $upscaleDir "4x-UltraSharp.pth"
  if (-not (Test-Path $ultraPath) -or ((Get-Item $ultraPath).Length -lt 60000000)) {
    Write-Host "  [GPU Upscale] 4x-UltraSharp.pth indiriliyor (~67 MB)..." -ForegroundColor Cyan
    $ultraUrl = "https://huggingface.co/lokCX/4x-Ultrasharp/resolve/main/4x-UltraSharp.pth"
    $dlOk = $false
    if (Get-Command curl.exe -ErrorAction SilentlyContinue) {
      & curl.exe -L -f --retry 5 -C - -o $ultraPath $ultraUrl
      if ($LASTEXITCODE -eq 0 -and (Test-Path $ultraPath) -and ((Get-Item $ultraPath).Length -ge 60000000)) {
        $dlOk = $true
      }
    }
    if (-not $dlOk) {
      try {
        Invoke-WebRequest -Uri $ultraUrl -OutFile $ultraPath -UseBasicParsing
      } catch {
        Write-Host "  [UYARI] 4x-UltraSharp.pth indirilemedi (ComfyUI yerlesik ImageScale + ImageSharpen yedegi kullanilacak)." -ForegroundColor Yellow
      }
    }
  } else {
    Write-Host "  [TAMAM] 4x-UltraSharp baski modeli hazir." -ForegroundColor DarkGreen
  }
}

if ($IncludeComfyFlux -and (Test-Path $ComfyApp)) {
  $ModelsDir = Join-Path $ComfyApp "models"
  Write-Host "  Not: Opsiyonel Flux modelleri (~24 GB) indiriliyor..." -ForegroundColor Gray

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
    "FLUX.1-dev ControlNet Union (Depth + Canny, ~6.6 GB)"
} else {
  Write-Host "  [BILGI] 2. Sayfa uretimi artik Antigravity CLI (agy) ile sifirdan yapildigi icin 24 GB Flux indirmesi atlandi." -ForegroundColor Gray
}

Write-Step "5/5: Hazirlik dogrulamasi tamamlandi!"
Write-Host "Klasor: $FactoryDir" -ForegroundColor Green
