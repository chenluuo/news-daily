"""使用 Argos 打包的 OPUS-MT 英中模型，在本机逐条翻译标题。"""
import hashlib
import io
from pathlib import Path
from urllib.request import Request, urlopen
from zipfile import ZipFile


MODEL_NAME = "translate-en_zh-1_9"
MODEL_URL = f"https://argos-net.com/v1/{MODEL_NAME}.argosmodel"
MODEL_SHA256 = "433e7c4f034d87fbe2353161e05f18646d7999452f801a4e1f0378522b9850ab"


def model_bytes(path):
    path = Path(path)
    if path.exists():
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() == MODEL_SHA256:
            return data
    request = Request(MODEL_URL, headers={"User-Agent": "news-daily/1.0"})
    with urlopen(request, timeout=45) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != MODEL_SHA256:
        raise ValueError("英中模型校验失败")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return data


def translate_offline(titles, path):
    import ctranslate2
    import sentencepiece

    with ZipFile(io.BytesIO(model_bytes(path))) as archive:
        tokenizer = sentencepiece.SentencePieceProcessor(
            model_proto=archive.read(f"{MODEL_NAME}/sentencepiece.model")
        )
        files = {name: archive.read(f"{MODEL_NAME}/model/{name}")
                 for name in ("config.json", "shared_vocabulary.json", "model.bin")}
    model = ctranslate2.Translator(MODEL_NAME, files=files, device="cpu",
                                  compute_type="int8", intra_threads=2)
    results = model.translate_batch(
        tokenizer.encode(titles, out_type=str), max_batch_size=24,
        beam_size=4, no_repeat_ngram_size=4, max_decoding_length=128,
    )
    return ["".join(result.hypotheses[0]).replace("▁", " ").strip() for result in results]
