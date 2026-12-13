"""Decode one staged PCM WAV with PocketSphinx's bundled offline English model."""
import audioop
import json
import os
from pathlib import Path
import re
import sys
import wave

from pocketsphinx import Decoder, get_model_path


def transcribe(source):
    # The native Windows decoder opens model filenames through narrow C calls.
    # Use ASCII paths relative to its installed data even for a Unicode project path.
    os.chdir(Path(get_model_path())/'en-us')
    decoder = Decoder(hmm='en-us',lm='en-us.lm.bin',dict='cmudict-en-us.dict',samprate=16_000,loglevel='ERROR')
    decoder.start_utt()
    with wave.open(str(source),'rb') as wav:
        width, channels, rate = wav.getsampwidth(),wav.getnchannels(),wav.getframerate()
        conversion = None
        while block := wav.readframes(4096):
            if width == 1:
                block=audioop.bias(block,width,-128)
            if channels == 2:
                block=audioop.tomono(block,width,.5,.5)
            if width != 2:
                block=audioop.lin2lin(block,width,2)
            block,conversion=audioop.ratecv(block,2,1,rate,16_000,conversion)
            decoder.process_raw(block,False,False)
    decoder.end_utt()
    rate=decoder.config['frate']
    return [{'text':re.sub(r'\(\d+\)$','',s.word),'start_ms':round(1000*s.start_frame/rate),'end_ms':round(1000*(s.end_frame+1)/rate)}
            for s in (decoder.seg() or ()) if not s.word.startswith(('<','['))]


if __name__ == '__main__':
    source,output=Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve()
    output.write_text(json.dumps(transcribe(source), ensure_ascii=False),encoding='utf-8')
