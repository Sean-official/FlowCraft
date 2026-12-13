param([string]$InputFile,[string]$OutputFile,[string]$RecognizerId)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$info = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers() |
    Where-Object Id -eq $RecognizerId | Select-Object -First 1
if (-not $info) { throw 'Requested local recognizer is unavailable' }
$recognizer = New-Object System.Speech.Recognition.SpeechRecognitionEngine($info)
try {
    $recognizer.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
    $recognizer.SetInputToWaveFile($InputFile)
    $phrases = New-Object System.Collections.ArrayList
    Register-ObjectEvent -InputObject $recognizer -EventName SpeechRecognized -SourceIdentifier 'flowcraft.speech.word'
    Register-ObjectEvent -InputObject $recognizer -EventName RecognizeCompleted -SourceIdentifier 'flowcraft.speech.end'
    $recognizer.RecognizeAsync([System.Speech.Recognition.RecognizeMode]::Multiple)
    $finished = Wait-Event -SourceIdentifier 'flowcraft.speech.end' -Timeout 75
    if (-not $finished -or $finished.SourceEventArgs.Error -or $finished.SourceEventArgs.Cancelled) {
        throw 'Offline recognition was interrupted'
    }
    foreach ($notice in @(Get-Event -SourceIdentifier 'flowcraft.speech.word' -ErrorAction SilentlyContinue)) {
        $phrase = $notice.SourceEventArgs.Result
        $offset = $phrase.Audio.AudioPosition.TotalMilliseconds
        [void]$phrases.Add(@{text=$phrase.Text; start_ms=[long][Math]::Round($offset);
            end_ms=[long][Math]::Round($offset+$phrase.Audio.Duration.TotalMilliseconds)})
    }
    $json = ConvertTo-Json -Depth 4 -InputObject @($phrases.ToArray()) -Compress
    [IO.File]::WriteAllText($OutputFile,$json,(New-Object Text.UTF8Encoding($false)))
}
finally {
    Unregister-Event -SourceIdentifier 'flowcraft.speech.word' -ErrorAction SilentlyContinue
    Unregister-Event -SourceIdentifier 'flowcraft.speech.end' -ErrorAction SilentlyContinue
    $recognizer.Dispose()
}
