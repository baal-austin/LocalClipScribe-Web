"""Run FunASR in its own Python environment so it does not alter Whisper's dependencies."""
import argparse
import json
import os
from pathlib import Path


def prepare_windows_runtime():
    """Avoid an older MSVC runtime bundled beside this machine's Anaconda Python."""
    if os.name != 'nt':
        return
    import ctypes
    system32 = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32'
    for name in ('msvcp140.dll', 'msvcp140_1.dll', 'msvcp140_2.dll', 'vcruntime140_1.dll'):
        ctypes.WinDLL(str(system32 / name))


def legacy_main():
    parser = argparse.ArgumentParser()
    parser.add_argument('audio')
    parser.add_argument('output')
    parser.add_argument('--hotwords')
    args = parser.parse_args()

    root = Path(__file__).resolve().parent
    os.environ.setdefault('MODELSCOPE_CACHE', str(root / 'models' / 'paraformer-cache'))
    prepare_windows_runtime()
    import torch
    from funasr import AutoModel

    manifest_path = os.environ.get('LCS_PARAFORMER_MANIFEST')
    if manifest_path:
        import sys
        sys.path.insert(0, str(root / 'backend'))
        from app.services.transcription.runtime_identity import runtime_record
        manifest = json.loads(Path(manifest_path).read_text(encoding='utf-8'))
        if runtime_record() != manifest['runtime']:
            raise RuntimeError('actual CUDA runtime differs from manifest')
        models = manifest['models']
        device = 'cuda'
    else:
        models = {'asr':'paraformer-zh','vad':'fsmn-vad','punc':'ct-punc'}
        device = 'cuda' if torch.cuda.is_available() else 'cpu'
    import time
    load_started = time.monotonic()
    print(f'正在加载 Paraformer 中文模型（{device.upper()}）', flush=True)
    model = AutoModel(model=models['asr'], vad_model=models['vad'],
                      punc_model=models['punc'], device=device, disable_update=True)
    if manifest_path and not next(model.model.parameters()).is_cuda:
        raise RuntimeError('model not loaded on CUDA')
    print('LCS_METRIC '+json.dumps({'model_load_seconds':time.monotonic()-load_started,'device':device}),flush=True)
    options = {'input': args.audio, 'sentence_timestamp': True, 'batch_size_s': 300}
    if args.hotwords and Path(args.hotwords).is_file() and Path(args.hotwords).stat().st_size:
        options['hotword'] = args.hotwords
    print('正在运行 Paraformer 识别', flush=True)
    inference_started=time.monotonic()
    result = model.generate(**options)
    print('LCS_METRIC '+json.dumps({'inference_seconds':time.monotonic()-inference_started}),flush=True)
    if not result:
        raise RuntimeError('Paraformer 没有返回识别结果')
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
    print('Paraformer 识别完成', flush=True)



PROTOCOL = 'lcs-paraformer-jsonl-v1'
MAX_RESPONSE = 8 * 1024 * 1024


def jsonl_main():
    import sys
    import time
    import wave
    import threading
    # Keep a dedicated protocol descriptor; native/Python stdout goes to stderr.
    wire = os.fdopen(os.dup(sys.stdout.fileno()), 'w', encoding='utf-8', buffering=1)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    def respond(value):
        encoded=json.dumps(value,ensure_ascii=True,allow_nan=False)
        if len(encoded.encode('utf-8')) > MAX_RESPONSE:
            encoded=json.dumps(dict(request_id=value.get('request_id'),success=False,
                                    structured_result=None,error_code='RESULT_TOO_LARGE'))
        wire.write(encoded+'\n');wire.flush()
    def read_request():
        line=sys.stdin.buffer.readline(65537)
        if not line:return None
        if len(line)>65536 or not line.endswith(b'\n'):raise ValueError('request too large')
        value=json.loads(line)
        if not isinstance(value,dict):raise ValueError('object required')
        return value
    parser=argparse.ArgumentParser()
    parser.add_argument('--jsonl',action='store_true')
    parser.add_argument('--chunk-root',required=True)
    args=parser.parse_args()
    root=Path(args.chunk_root).resolve(strict=True)
    respond(dict(type='hello',protocol=PROTOCOL,pid=os.getpid()))
    start=read_request()
    if not start or start.get('type')!='start' or start.get('protocol')!=PROTOCOL:return
    parent=start.get('parent_pid')
    if type(parent) is not int or parent<=0:raise ValueError('invalid parent')
    if os.name!='nt':
        if os.getppid()!=parent:return
        def watch_parent():
            import signal
            while True:
                if os.getppid()!=parent:os.killpg(os.getpgrp(),signal.SIGKILL)
                time.sleep(.1)
        threading.Thread(target=watch_parent,daemon=True).start()
    try:
        prepare_windows_runtime()
        sys.path.insert(0,str(Path(__file__).resolve().parent/'backend'))
        from app.services.transcription.runtime_identity import runtime_record
        import torch
        from funasr import AutoModel
        manifest_path=os.environ['LCS_PARAFORMER_MANIFEST']
        manifest=json.loads(Path(manifest_path).read_text(encoding='utf-8'))
        if runtime_record()!=manifest['runtime']:raise RuntimeError('runtime identity changed')
        models=manifest['models'];loaded=time.monotonic()
        from paraformer_engine import load_cuda_models, require_cuda as check_cuda, generate_cuda
        model=load_cuda_models(manifest)
        def require_cuda():
            check_cuda(model)
        require_cuda()
        respond(dict(type='ready',protocol=PROTOCOL,device='cuda',model_load_seconds=time.monotonic()-loaded))
    except Exception:
        respond(dict(type='init_error',protocol=PROTOCOL,error_code='MODEL_INIT_FAILED'));return
    previous=-1
    while True:
        request=None
        try:
            request=read_request()
            if request is None or request.get('type')=='shutdown':return
            rid=request.get('request_id');index=request.get('chunk_index');duration=request.get('expected_duration_ms')
            if (not isinstance(rid,str) or not 1<=len(rid)<=128 or type(index) is not int
                    or not previous<index<48 or type(duration) is not int or duration<=0):raise ValueError('invalid request identity')
            path=Path(request['chunk_path']).resolve(strict=True)
            if path.parent!=root or path.suffix!='.wav':raise ValueError('chunk outside task')
            with wave.open(str(path),'rb') as wav:
                if wav.getframerate()!=16000 or wav.getnchannels()!=1 or wav.getsampwidth()!=2 or wav.getcomptype()!='NONE':raise ValueError('invalid PCM')
                if (wav.getnframes()*1000+15999)//16000!=duration:raise ValueError('duration mismatch')
            opts=request.get('inference_options')
            if not isinstance(opts,dict) or set(opts)!={'hotwords_path'}:raise ValueError('invalid options')
            options=dict(input=str(path),sentence_timestamp=True,batch_size_s=300,cache={})
            hotwords=opts['hotwords_path']
            if hotwords is not None:
                hotwords=Path(hotwords).resolve(strict=True)
                if hotwords.parent!=root or hotwords.stat().st_size>32768:raise ValueError('invalid hotwords')
                options['hotword']=str(hotwords)
            require_cuda()
            t=time.monotonic();result=generate_cuda(model,path,hotwords);elapsed=time.monotonic()-t
            require_cuda()
            if not result:raise ValueError('empty ASR result')
            previous=index
            respond(dict(request_id=rid,success=True,structured_result=result,error_code=None,inference_seconds=elapsed))
        except BrokenPipeError:return
        except Exception:
            respond(dict(request_id=request.get('request_id') if isinstance(request,dict) else None,
                         success=False,structured_result=None,error_code='INFERENCE_FAILED'))
            return


if __name__ == '__main__':
    import sys
    if '--jsonl' in sys.argv:jsonl_main()
    else:legacy_main()
