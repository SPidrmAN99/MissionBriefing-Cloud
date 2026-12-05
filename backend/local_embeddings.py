"""Corpus-trained co-occurrence embeddings for local GraphRAG without a model service."""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter, defaultdict


TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_'-]*", re.IGNORECASE)
STOP_WORDS = frozenset("a an the and or but if then else of in on at to for from by with as is are was were be been being it its this that these those into about over under between through during after before than so such can could may might will would should do does did have has had not no yes you your we our they their i me my what which who when where why how".split())
CONTEXT_DIM = 512
LEXICAL_DIM = 512


def tokenize(text: str) -> list[str]:
    return [token.casefold() for token in TOKEN_RE.findall(text or "") if token.casefold() not in STOP_WORDS]


def _hash(value: str, dimensions: int) -> tuple[int, float]:
    raw = hashlib.blake2b(value.encode("utf-8"), digest_size=8).digest()
    integer = int.from_bytes(raw, "little")
    return integer % dimensions, (1.0 if integer & (1 << 63) else -1.0)


class LocalEmbeddingModel:
    """A deterministic word/context distributional embedding trained on indexed text.

    Each vector combines normalized positive-PMI context profiles with signed hashed
    unigrams and bigrams. The fixed 1,024 dimensions keep one conversation's vectors
    comparable; retraining re-embeds that conversation as its corpus grows.
    """

    def __init__(self, document_count: int, idf: dict[str, float], contexts: dict[str, list[float]]):
        self.document_count = document_count
        self.idf = idf
        self.contexts = contexts

    @classmethod
    def fit(cls, documents: list[str], window: int = 4) -> "LocalEmbeddingModel":
        tokenized = [tokenize(text) for text in documents]
        df: Counter[str] = Counter()
        cooccurrence: dict[str, Counter[int]] = defaultdict(Counter)
        word_totals: Counter[str] = Counter()
        context_totals: Counter[int] = Counter()
        total = 0.0
        for tokens in tokenized:
            df.update(set(tokens))
            for index, word in enumerate(tokens):
                for other_index in range(max(0, index - window), min(len(tokens), index + window + 1)):
                    if other_index == index:
                        continue
                    context = tokens[other_index]
                    bucket, _ = _hash(context, CONTEXT_DIM)
                    weight = 1.0 / abs(other_index - index)
                    cooccurrence[word][bucket] += weight
                    word_totals[word] += weight
                    context_totals[bucket] += weight
                    total += weight
        doc_count = max(1, len(documents))
        idf = {word: math.log(1.0 + doc_count / (1.0 + frequency)) for word, frequency in df.items()}
        contexts: dict[str, list[float]] = {}
        if total:
            for word, counts in cooccurrence.items():
                vector = [0.0] * CONTEXT_DIM
                row_total = word_totals[word]
                for bucket, amount in counts.items():
                    denominator = row_total * context_totals[bucket]
                    if denominator:
                        pmi = math.log(max(amount * total / denominator, 1e-12))
                        if pmi > 0:
                            vector[bucket] = pmi
                norm = math.sqrt(sum(value * value for value in vector))
                if norm:
                    contexts[word] = [value / norm for value in vector]
        return cls(doc_count, idf, contexts)

    def embed(self, text: str) -> list[float]:
        tokens = tokenize(text)
        if not tokens:
            return [0.0] * (CONTEXT_DIM + LEXICAL_DIM)
        semantic = [0.0] * CONTEXT_DIM
        lexical = [0.0] * LEXICAL_DIM
        frequencies = Counter(tokens)
        features = list(frequencies.items())
        features.extend((f"{left} {right}", 1) for left, right in zip(tokens, tokens[1:]))
        for token, frequency in frequencies.items():
            vector = self.contexts.get(token)
            if vector:
                weight = (1.0 + math.log(frequency)) * self.idf.get(token, 1.0)
                for index, value in enumerate(vector):
                    semantic[index] += value * weight
        for feature, frequency in features:
            bucket, sign = _hash(feature, LEXICAL_DIM)
            weight = (1.0 + math.log(frequency)) * self.idf.get(feature, self.idf.get(feature.split()[0], 1.0))
            lexical[bucket] += sign * weight
        semantic_norm = math.sqrt(sum(value * value for value in semantic))
        lexical_norm = math.sqrt(sum(value * value for value in lexical))
        if semantic_norm:
            semantic = [value / semantic_norm * 0.72 for value in semantic]
        if lexical_norm:
            lexical = [value / lexical_norm * 0.28 for value in lexical]
        return semantic + lexical

    def to_dict(self) -> dict:
        return {"document_count": self.document_count, "idf": self.idf, "contexts": self.contexts,
                "context_dim": CONTEXT_DIM, "lexical_dim": LEXICAL_DIM, "algorithm": "cooccurrence-ppmi-hash-v1"}

    @classmethod
    def from_dict(cls, value: dict) -> "LocalEmbeddingModel":
        if value.get("algorithm") != "cooccurrence-ppmi-hash-v1":
            raise ValueError("The saved local embedding algorithm version is not supported.")
        return cls(int(value.get("document_count", 1)), value.get("idf", {}), value.get("contexts", {}))
