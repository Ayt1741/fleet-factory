#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sparse-рука bge-m3 — ЗАМЕР, не внедрение.

Что делает: считает разреженные веса токенов моделью BAAI/bge-m3 (официальная
реализация FlagEmbedding, return_sparse=True) и отдаёт руку {номер записи: скор}
в том же виде, что fts/like/лем/век — чтобы DBSF слил её как равноправную руку.

ПОЧЕМУ: по отчёту 2026-11-26 это единственный незамеренный резерв. Три промаха
(1952, 2087, 2101) проигрывают именно лексической руке — sparse-веса той же
модели, которую проект уже гоняет, должны закрыть эту дыру. Авторы модели прямо
описывают hybrid = dense + sparse + реранк:
  https://huggingface.co/BAAI/bge-m3
  https://github.com/FlagOpen/FlagEmbedding/blob/master/research/BGE_M3/README.md

В песочнице агента не запускается (torch bge-m3 = mmap 2,27 ГБ при лимите 2 ГБ),
поэтому считается в Actions на 16 ГБ.

Формат файла весов (данные/спарс-записи.jsonl, по строке на запись):
  {"н": 12, "в": {"<token_id>": 0.37, ...}}
"""
import os, json, re

БАЗА_Ф = os.path.dirname(os.path.abspath(__file__))
ФАЙЛ = os.path.join(БАЗА_Ф, "данные", "спарс-записи.jsonl")


def модель():
    """Официальная реализация. Ленивая: грузится один раз на весь шаг."""
    глоб = globals()
    if "М" in глоб:
        return глоб["М"]
    try:
        from FlagEmbedding import BGEM3FlagModel
        м = BGEM3FlagModel("BAAI/bge-m3", use_fp16=False)
        print("sparse: FlagEmbedding.BGEM3FlagModel загружен", flush=True)
    except Exception as e:
        print("sparse: FlagEmbedding не поднялся, пробую руками:", repr(e)[:200], flush=True)
        м = _ручная_модель()
    глоб["М"] = м
    return м


def _ручная_модель():
    """Запасной путь: те же веса через transformers. Порядок ровно как в
    FlagEmbedding: relu(sparse_linear(hidden)) → максимум по позициям одного токена."""
    import torch
    from transformers import AutoModel, AutoTokenizer
    tok = AutoTokenizer.from_pretrained("BAAI/bge-m3")
    mod = AutoModel.from_pretrained("BAAI/bge-m3").eval()
    лин = getattr(mod, "sparse_linear", None)
    if лин is None:
        raise RuntimeError("в модели нет sparse_linear — ручной путь невозможен")

    class Ручная:
        name = "ручная"

        def encode(self, тексты, batch_size=8, max_length=1024, return_sparse=False, **кв):
            if isinstance(тексты, str):
                тексты = [тексты]
            выход = []
            with torch.no_grad():
                for i in range(0, len(тексты), batch_size):
                    пачка = [т or " " for т in тексты[i:i + batch_size]]
                    enc = tok(пачка, padding=True, truncation=True, max_length=max_length,
                              return_tensors="pt")
                    h = mod(**enc).last_hidden_state
                    w = torch.relu(лин(h))            # (B, L, 1)
                    ids = enc["input_ids"]
                    маска = enc["attention_mask"]
                    for b in range(len(пачка)):
                        слова = {}
                        for поз in range(ids.shape[1]):
                            if not маска[b, поз]:
                                continue
                            t = str(int(ids[b, поз]))
                            v = float(w[b, поз, 0])
                            if v <= 0:
                                continue
                            if v > слова.get(t, 0.0):
                                слова[t] = v
                        выход.append({"lexical_weights": слова})
            return выход

    return Ручная()


def посчитать_записи(тексты, размер_пачки=8, макс_токенов=1024, каждые=200):
    """тексты: [(номер, текст)] → пишет ФАЙЛ. Возвращает число записей."""
    м = модель()
    os.makedirs(os.path.join(БАЗА_Ф, "данные"), exist_ok=True)
    n = 0
    import time
    т0 = time.time()
    with open(ФАЙЛ, "w", encoding="utf-8") as ф:
        for i in range(0, len(тексты), размер_пачки):
            пачка = тексты[i:i + размер_пачки]
            рез = м.encode([т or " " for _, т in пачка], batch_size=размер_пачки,
                           max_length=макс_токенов, return_sparse=True)
            for (н, _), р in zip(пачка, рез):
                вес = р.get("lexical_weights", р) if isinstance(р, dict) else р
                # ключи могут прийти как int — приводим к строке для JSON
                вес = {str(k): round(float(v), 6) for k, v in вес.items() if float(v) > 0}
                ф.write(json.dumps({"н": int(н), "в": вес}, ensure_ascii=False) + "\n")
                n += 1
            if каждые and n % каждые < размер_пачки:
                print(f"  sparse-веса: {n}/{len(тексты)}  {time.time() - т0:.0f} с", flush=True)
    print(f"sparse-веса готовы: {n} записей, {os.path.getsize(ФАЙЛ) // 1024} КБ", flush=True)
    return n


def загрузить():
    """{номер: {token_id: вес}} — кэш в памяти, грузится один раз."""
    глоб = globals()
    if "ВЕСА" in глоб:
        return глоб["ВЕСА"]
    if not os.path.exists(ФАЙЛ):
        raise FileNotFoundError(f"нет {ФАЙЛ} — сначала посчитать веса")
    веса = {}
    with open(ФАЙЛ, encoding="utf-8") as ф:
        for стр in ф:
            if not стр.strip():
                continue
            о = json.loads(стр)
            веса[int(о["н"])] = {k: float(v) for k, v in о["в"].items()}
    глоб["ВЕСА"] = веса
    print(f"sparse: загружено {len(веса)} записей", flush=True)
    return веса


def вектор_запроса(текст):
    м = модель()
    рез = м.encode([текст or " "], batch_size=1, max_length=1024, return_sparse=True)[0]
    вес = рез.get("lexical_weights", рез) if isinstance(рез, dict) else рез
    return {str(k): float(v) for k, v in вес.items() if float(v) > 0}


def рука(текст, сколько=400):
    """{номер записи: скор} — скалярное произведение разреженных весов запроса и записи.
    Ограничение глубины: DBSF всё равно нормирует по распределению руки, а полный
    проход по 2 тыс. записей на каждый запрос замедлил бы замер без пользы."""
    q = вектор_запроса(текст)
    if not q:
        return {}
    веса = загрузить()
    скоры = {}
    for н, wd in веса.items():
        s = 0.0
        for t, wq in q.items():
            wд = wd.get(t)
            if wд:
                s += wq * wд
        if s > 0:
            скоры[н] = s
    if not скоры:
        return {}
    # оставляем те же 400 кандидатов, что и векторная рука — сопоставимое сравнение
    if len(скоры) > сколько:
        порог = sorted(скоры.values(), reverse=True)[сколько - 1]
        скоры = {н: с for н, с in скоры.items() if с >= порог}
    return скоры


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "считай":
        import sqlite3
        con = sqlite3.connect(sys.argv[2] if len(sys.argv) > 2 else "данные/поиск-индекс.db")
        стр = [(н, т) for н, т in con.execute("SELECT н, текст FROM записи ORDER BY н")]
        con.close()
        print("записей в индексе:", len(стр), flush=True)
        посчитать_записи(стр)
    elif len(sys.argv) > 1 and sys.argv[1] == "пробa":
        r = рука(sys.argv[2] if len(sys.argv) > 2 else "перед каждым ответом читать переписку")
        print("найдено записей:", len(r))
        for н, с in sorted(r.items(), key=lambda п: -п[1])[:10]:
            print(f"  {н}: {с:.3f}")
