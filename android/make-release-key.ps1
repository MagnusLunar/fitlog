# 生成热量账本（fitlog）Android 正式签名钥匙文件（android/fitlog-release.jks）。
#
# 重要提醒：
# 1. 请务必把生成的 android/fitlog-release.jks 文件和你输入的密码备份到安全的地方（如密码管理器或离线备份）。
# 2. 钥匙文件或密码一旦丢失，就无法为已安装的 APP 出覆盖升级包（安卓只允许同一签名覆盖安装）。
# 3. 本脚本不会写死、也不会自动生成密码，所有密码均由 keytool 交互式提示你自行输入。
# 4. 生成的 .jks 文件和 keystore.properties 均已在 .gitignore 中忽略，切勿提交到 Git。

$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$keystorePath = Join-Path $scriptDir "fitlog-release.jks"
$propsPath = Join-Path $scriptDir "keystore.properties"
$aliasName = "fitlog"

Write-Host "============================================================"
Write-Host "  热量账本（fitlog）Android 正式签名钥匙生成脚本"
Write-Host "============================================================"
Write-Host "重要提醒：钥匙文件和密码请务必备份到安全的地方，丢了就没法给已安装的 APP 出升级包。"
Write-Host ""

if (Test-Path -LiteralPath $keystorePath) {
    Write-Error "钥匙文件已存在：$keystorePath 。为避免误覆盖已有签名钥匙，已中止操作。"
    exit 1
}

# 优先使用 Android Studio 自带 JBR 的 keytool
$candidates = @(
    "C:\Program Files\Android\Android Studio\jbr\bin\keytool.exe"
)
if ($env:JAVA_HOME) {
    $candidates += (Join-Path $env:JAVA_HOME "bin\keytool.exe")
}

$keytoolPath = $null
foreach ($candidate in $candidates) {
    if (Test-Path -LiteralPath $candidate) {
        $keytoolPath = $candidate
        break
    }
}
if (-not $keytoolPath) {
    $cmd = Get-Command keytool -ErrorAction SilentlyContinue
    if ($cmd) {
        $keytoolPath = $cmd.Source
    }
}

if (-not $keytoolPath) {
    Write-Error "未找到 keytool。请确认已安装 Android Studio（自带 JBR）或已正确设置 JAVA_HOME。"
    exit 1
}

Write-Host "使用 keytool：$keytoolPath"
Write-Host "目标文件：$keystorePath"
Write-Host "密钥别名：$aliasName（RSA 4096，有效期 10000 天）"
Write-Host ""
Write-Host "接下来 keytool 会交互式提示你输入密钥库密码、证书信息与密钥密码，请按提示填写："
Write-Host ""

& $keytoolPath `
    -genkeypair `
    -v `
    -keystore $keystorePath `
    -alias $aliasName `
    -keyalg RSA `
    -keysize 4096 `
    -validity 10000

if ($LASTEXITCODE -ne 0) {
    Write-Error "keytool 执行失败（退出码 $LASTEXITCODE），未生成钥匙文件。"
    exit $LASTEXITCODE
}

Write-Host ""
Write-Host "============================================================"
Write-Host "  签名钥匙已生成：$keystorePath"
Write-Host "============================================================"
Write-Host ""
Write-Host "下一步：请手动创建配置文件 $propsPath，填入以下模板内容（替换为你的实际密码）："
Write-Host ""
Write-Host "storeFile=fitlog-release.jks"
Write-Host "storePassword=你刚才输入的密钥库密码"
Write-Host "keyAlias=$aliasName"
Write-Host "keyPassword=你刚才输入的密钥密码"
Write-Host ""
Write-Host "再次提醒：请立即把 fitlog-release.jks 和密码备份到安全的地方，切勿提交到 Git。"
