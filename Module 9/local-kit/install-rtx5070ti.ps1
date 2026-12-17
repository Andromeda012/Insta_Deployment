param(
  [string]$InstallRoot = "C:\ComfyUI"
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Write-Step($msg) {
  Write-Host "`n>>> $msg" -ForegroundColor Cyan
}

function Ensure-Dir($dir) {
  if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
}

function Find-7Zip {
  $candidates = @(
    (Get-Command "7z.exe" -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue),
    (Get-Command "7zr.exe" -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue),
    "C:\Program Files\7-Zip\7z.exe",
    "C:\Program Files (x86)\7-Zip\7z.exe",
    "$InstallRoot\_tools\7zr.exe"
  ) | Where-Object { $_ -and (Test-Path $_) }
  if ($candidates.Count -gt 0) { return $candidates[0] }

  $toolsDir = "$InstallRoot\_tools"
  Ensure-Dir $toolsDir
  $sevenZr = "$toolsDir\7zr.exe"
  Write-Step "7-Zip bulunamadi, resmi 7zr.exe araci indiriliyor..."
  curl.exe -L --fail --retry 3 -o $sevenZr "https://www.7-zip.org/a/7zr.exe"
  if ($LASTEXITCODE -ne 0 -or -not (Test-Path $sevenZr)) {
    throw "7zr.exe indirilemedi. Lutfen https://www.7-zip.org adresinden 7-Zip kurup tekrar deneyin."
  }
  return $sevenZr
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

Write-Step "1/6: NVIDIA GPU ve disk alani kontrol ediliyor..."
Ensure-Dir $InstallRoot
$drive = Split-Path -Qualifier $InstallRoot
$disk = Get-PSDrive ($drive.TrimEnd(':')) -ErrorAction SilentlyContinue
if ($disk -and ($disk.Free / 1GB) -lt 28) {
  Write-Warning "Hedef surucude ($drive) yaklasik $([math]::Round($disk.Free/1GB,1)) GB bos alan var. Onerilen: en az 30 GB."
}
$nvsmi = Get-Command "nvidia-smi" -ErrorAction SilentlyContinue
if ($nvsmi) {
  & nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader
} else {
  Write-Warning "nvidia-smi bulunamadi. RTX 5070 Ti NVIDIA surucusunun kurulu oldugundan emin olun."
}

Write-Step "2/6: ComfyUI Windows Portable (NVIDIA) indiriliyor ve aciliyor..."
$portableRoot = "$InstallRoot\ComfyUI_windows_portable"
$comfyApp = "$portableRoot\ComfyUI"
$pyExe = "$portableRoot\python_embeded\python.exe"

if (-not (Test-Path $pyExe)) {
  $sevenZip = Find-7Zip
  $archiveUrl = "https://github.com/Comfy-Org/ComfyUI/releases/download/v0.47.0/ComfyUI_windows_portable_nvidia.7z"
  try {
    $rel = Invoke-RestMethod -Uri "https://api.github.com/repos/Comfy-Org/ComfyUI/releases/latest" -Headers @{ "User-Agent" = "GlobalMobilyaInstaller" } -TimeoutSec 15
    $asset = $rel.assets | Where-Object { $_.name -eq "ComfyUI_windows_portable_nvidia.7z" } | Select-Object -First 1
    if (-not $asset) {
      $asset = $rel.assets | Where-Object { $_.name -like "*windows_portable_nvidia*.7z" -and $_.name -notlike "*arm64*" -and $_.name -notlike "*cu126*" } | Select-Object -First 1
    }
    if ($asset -and $asset.browser_download_url) { $archiveUrl = $asset.browser_download_url }
  } catch {
    Write-Host "  GitHub API yanit vermedi, dogrulanmis v0.47.0 surumu indiriliyor..." -ForegroundColor DarkGray
  }

  $archivePath = "$InstallRoot\ComfyUI_windows_portable_nvidia.7z"
  Download-WithResume $archiveUrl $archivePath 1000000000 "ComfyUI Windows Portable NVIDIA (~2 GB)"
  Write-Host "  Arsiv cikartiliyor ($InstallRoot)... Bu islem 2-5 dakika surebilir." -ForegroundColor Yellow
  & $sevenZip x $archivePath "-o$InstallRoot" -y | Out-Null
  if (-not (Test-Path $pyExe)) {
    throw "ComfyUI cikartildi fakat $pyExe bulunamadi. Lutfen $InstallRoot klasorunu kontrol edin."
  }
} else {
  Write-Host "  [TAMAM] ComfyUI Portable zaten kurulu: $portableRoot" -ForegroundColor DarkGreen
}

Write-Step "3/6: RTX 5070 Ti (Blackwell sm_120 / CUDA 12.8+) PyTorch dogrulaniyor..."
$torchCheck = & $pyExe -c "import torch; archs = getattr(torch.cuda, 'get_arch_list', lambda: [])(); print((torch.version.cuda or '') + '|' + ','.join(archs))" 2>&1
Write-Host "  Mevcut PyTorch CUDA/Arch: $torchCheck" -ForegroundColor Gray
if ($torchCheck -notmatch "sm_120") {
  Write-Host "  Blackwell (sm_120) icin PyTorch CUDA 12.8 (+cu128) kuruluyor..." -ForegroundColor Yellow
  & $pyExe -m pip install --upgrade torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu128
  if ($LASTEXITCODE -ne 0) { throw "PyTorch cu128 guncellemesi basarisiz oldu." }
} else {
  Write-Host "  [TAMAM] PyTorch zaten sm_120 (RTX 50 serisi) destekliyor." -ForegroundColor DarkGreen
}

Write-Step "4/6: ComfyUI-GGUF eklentisi ve gerekli Python kutuphaneleri kuruluyor..."
$customNodesDir = "$comfyApp\custom_nodes"
Ensure-Dir $customNodesDir
$ggufNodeDir = "$customNodesDir\ComfyUI-GGUF"
if (-not (Test-Path "$ggufNodeDir\__init__.py")) {
  $gitCmd = Get-Command "git.exe" -ErrorAction SilentlyContinue
  if ($gitCmd) {
    & $gitCmd.Source clone --depth 1 "https://github.com/city96/ComfyUI-GGUF.git" $ggufNodeDir
  } else {
    $ggufZip = "$InstallRoot\_tools\ComfyUI-GGUF.zip"
    Download-WithResume "https://github.com/city96/ComfyUI-GGUF/archive/refs/heads/main.zip" $ggufZip 20000 "ComfyUI-GGUF ZIP"
    Expand-Archive -Path $ggufZip -DestinationPath $customNodesDir -Force
    if (Test-Path "$customNodesDir\ComfyUI-GGUF-main") {
      if (Test-Path $ggufNodeDir) { Remove-Item $ggufNodeDir -Recurse -Force }
      Rename-Item "$customNodesDir\ComfyUI-GGUF-main" "ComfyUI-GGUF"
    }
  }
} else {
  Write-Host "  [TAMAM] ComfyUI-GGUF zaten kurulu." -ForegroundColor DarkGreen
}
& $pyExe -m pip install --upgrade gguf sentencepiece protobuf timm
if ($LASTEXITCODE -ne 0) { throw "gguf/timm Python paketi kurulamadi." }

Write-Step "5/6: Qwen-Image-Edit-2509 + Coklu Aci Modelleri indiriliyor (~22.7 GB)..."
$modelsDir = "$comfyApp\models"
Download-WithResume `
  "https://huggingface.co/QuantStack/Qwen-Image-Edit-2509-GGUF/resolve/main/Qwen-Image-Edit-2509-Q4_K_M.gguf" `
  "$modelsDir\diffusion_models\Qwen-Image-Edit-2509-Q4_K_M.gguf" `
  10000000000 `
  "Qwen-Image-Edit-2509 GGUF Q4_K_M (~12.4 GB)"

Download-WithResume `
  "https://huggingface.co/Comfy-Org/Qwen-Image_ComfyUI/resolve/main/split_files/text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors" `
  "$modelsDir\text_encoders\qwen_2.5_vl_7b_fp8_scaled.safetensors" `
  8000000000 `
  "Qwen2.5-VL 7B FP8 Text Encoder (~8.9 GB)"

Download-WithResume `
  "https://huggingface.co/Comfy-Org/Qwen-Image_ComfyUI/resolve/main/split_files/vae/qwen_image_vae.safetensors" `
  "$modelsDir\vae\qwen_image_vae.safetensors" `
  200000000 `
  "Qwen Image VAE (~242 MB)"

Download-WithResume `
  "https://huggingface.co/dx8152/Qwen-Edit-2509-Multiple-angles/resolve/main/%E9%95%9C%E5%A4%B4%E8%BD%AC%E6%8D%A2.safetensors" `
  "$modelsDir\loras\qwen_edit_2509_multi_angles.safetensors" `
  180000000 `
  "Multiple-Angles Kamera LoRA (~225 MB)"

Download-WithResume `
  "https://huggingface.co/lightx2v/Qwen-Image-Lightning/resolve/main/Qwen-Image-Edit-2509/Qwen-Image-Edit-2509-Lightning-8steps-V1.0-bf16.safetensors" `
  "$modelsDir\loras\Qwen-Image-Edit-2509-Lightning-8steps-V1.0-bf16.safetensors" `
  700000000 `
  "Qwen-Image Lightning 8-Step LoRA (~810 MB)"

Download-WithResume `
  "https://huggingface.co/lokCX/4x-Ultrasharp/resolve/main/4x-UltraSharp.pth" `
  "$modelsDir\upscale_models\4x-UltraSharp.pth" `
  60000000 `
  "4x-UltraSharp Baski Yukseltme Modeli (~67 MB)"

Write-Step "6/6: Modul 9 yerel kopru dosyalari kopyalaniyor..."
$kitDest = "$InstallRoot\modul9_yerel"
Ensure-Dir $kitDest
Copy-Item "$PSScriptRoot\bridge.py" "$kitDest\bridge.py" -Force
Copy-Item "$PSScriptRoot\2_BASLAT_MODUL9_YEREL.bat" "$kitDest\2_BASLAT_MODUL9_YEREL.bat" -Force
$indexCandidate1 = Join-Path $PSScriptRoot "index.html"
$indexCandidate2 = Join-Path (Split-Path -Parent $PSScriptRoot) "index.html"
if (Test-Path $indexCandidate1) {
  Copy-Item $indexCandidate1 "$kitDest\index.html" -Force
} elseif (Test-Path $indexCandidate2) {
  Copy-Item $indexCandidate2 "$kitDest\index.html" -Force
}

Write-Host "`n[BASARILI] Tum ComfyUI + RTX 5070 Ti + Qwen-Image-Edit modelleri kuruldu!" -ForegroundColor Green
