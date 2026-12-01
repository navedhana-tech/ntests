# Starts the local model for the agents: all the context in one slot, and no vision model, which they don't use.
# Thinking is switched off per request by the agents.
param(
    [string]$Model = "$env:USERPROFILE\.cache\huggingface\hub\models--openresearchtools--Qwen3.5-4B-GGUF\snapshots\29b57c36b0daf76cad64c109a2b42d098d0e79fa\Qwen3.5-4B-Q4_K_M.gguf",
    [string]$Server = "$env:USERPROFILE\.docker\bin\inference\llama-server.exe",
    [string]$Device = "Vulkan1",
    [int]$Context = 8192,
    [int]$Port = 8080,
    [switch]$Vision  # loads the vision model too, using more VRAM, for run_learning_agent.py --vision
)
$VisionArgs = if ($Vision) { @('--mmproj', "`"$(Join-Path (Split-Path $Model) 'Qwen3.5-4B-mmproj-f16.gguf')`"") } else { @() }
Start-Process -FilePath $Server -WindowStyle Hidden -ArgumentList (@('-m', "`"$Model`"", '--device', $Device, '-ngl', '99', '-c', $Context, '-np', '1', '--host', '127.0.0.1', '--port', $Port) + $VisionArgs)
