param(
    [ValidateSet("fun-asr-nano", "sensevoice", "paraformer")]
    [string]$Model = "fun-asr-nano",
    [ValidateSet("cuda", "cpu")]
    [string]$Device = "cuda",
    [int]$Port = 8001
)

$command = Get-Command funasr-server -ErrorAction SilentlyContinue
if (-not $command) {
    throw "未找到 funasr-server。请先按 docs/configuration.md 创建独立 FunASR 环境。"
}

& $command.Source --model $Model --device $Device --port $Port
