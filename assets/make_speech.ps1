Add-Type -AssemblyName System.Speech

$script = @"
Here is something most people get wrong about learning any new skill. They believe talent is the starting line. It isn't. Talent is just the first lap.
When I started editing videos, I was terrible. My first ten videos took twelve hours each, and almost nobody watched them. I almost quit. But I changed one thing. I stopped trying to make every video perfect, and started shipping one small improvement every week.
Within three months, my editing time dropped from twelve hours to four. Within six months, one of those videos reached two hundred thousand views. The lesson is simple. Consistency beats intensity, because consistency compounds.
Most people overestimate what they can do in a day, and underestimate what they can do in a year. The compound effect is quiet. It does not feel like progress until suddenly it does. So stop waiting for motivation, and build a system instead.
Here is what I want you to do today. Pick one skill you have been putting off. Spend twenty minutes on it. Not two hours. Twenty minutes. Then do it again tomorrow. That is it. That is the whole strategy.
"@

$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$synth.SelectVoice('Microsoft David Desktop')
$synth.Rate = -1
$synth.Volume = 100
$synth.SetOutputToWaveFile((Join-Path $PSScriptRoot 'speech.wav'))
$synth.Speak($script)
$synth.Dispose()

$file = Get-Item (Join-Path $PSScriptRoot 'speech.wav')
Write-Output ("WAV_OK {0} bytes" -f $file.Length)
