from typing import List

from pydantic import BaseModel


class TopicSummary(BaseModel):
    topic: str
    count: int
    avg_sentiment: float


class SentimentSummaryResponse(BaseModel):
    distribution: dict[str, int]
    avg_score: float
    total: int
    topics: List[TopicSummary]
