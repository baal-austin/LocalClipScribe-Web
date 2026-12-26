"""Shared D2-A CUDA model implementation. No IPC, jobs, or model singleton here."""


def require_cuda(model):
    import torch

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA required")
    for component in (model.model, model.vad_model, model.punc_model):
        parameters = list(component.parameters())
        if not parameters or any(not p.is_cuda for p in parameters):
            raise RuntimeError("all model components must remain on CUDA")


def load_cuda_models(manifest):
    import time

    from funasr import AutoModel

    models = manifest["models"]
    started = time.monotonic()
    model = AutoModel(
        model=models["asr"],
        vad_model=models["vad"],
        punc_model=models["punc"],
        device="cuda",
        disable_update=True,
    )
    require_cuda(model)
    model._lcs_model_load_seconds = time.monotonic() - started
    return model


def generate_cuda(model, path, hotwords=None):
    require_cuda(model)
    options = {
        "input": str(path),
        "sentence_timestamp": True,
        "batch_size_s": 300,
        "cache": {},
    }
    if hotwords is not None:
        options["hotword"] = str(hotwords)
    result = model.generate(**options)
    require_cuda(model)
    if not result:
        raise ValueError("empty ASR result")
    return result
