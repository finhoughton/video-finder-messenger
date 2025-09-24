from __future__ import annotations

import asyncio
import json
import logging
import pathlib
from dataclasses import dataclass, field
from datetime import datetime
from functools import wraps
from typing import Callable, Iterator, TypeVar

import googleapiclient.discovery
import googleapiclient.http
import requests

Resource = googleapiclient.discovery.Resource
build = googleapiclient.discovery.build
HttpRequest = googleapiclient.http.HttpRequest

T_1 = TypeVar("T_1")
T_2 = TypeVar("T_2")
T_3 = TypeVar("T_3")

LOGFILENAME = r"log.log" # log log

logging.basicConfig(
    filename=LOGFILENAME,
    format="%(asctime)s - %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S%z",
    level=logging.INFO
)

SECRETS = json.loads(pathlib.Path("secrets.json").read_text())["keys"]

HEADER: dict[str, str] = {
    "Authorization": SECRETS["Authorization"]
}

RECIPIENTS: dict[str, str] = json.loads(pathlib.Path("recipients.json").read_text())

YOUTUBE: Resource = build(
    "youtube",
    "v3",
    developerKey=SECRETS["API_KEY"],
    cache_discovery=False)

RECENT_VIDEO_DATA = pathlib.Path("data.json")
CHANNEL_DATA = pathlib.Path("channels.json")

@dataclass
class Video:
    channel: Channel
    title: str
    uploaded_at: datetime
    video_id: str
    url: str = field(init=False, hash=False)

    def __post_init__(self) -> None:
        self.url = f"https://www.youtube.com/watch?v={self.video_id}"


def avoid_sentinels(
        func: Callable[[T_1], T_2],
        sentinels: dict[T_3, T_2]
        ) -> Callable[[T_1 | T_3], T_2]:

    """
    >>> def reciprocal(x):
    >>>    return 1 / x
    
    >>> reciprocal = avoid_sentinels(reciprocal, {0: float("inf")})

    would modify the reciprocal function to return `float("inf")` if the argument is `0`
    """
    @wraps(func)
    def wrapper(arg: T_1 | T_3) -> T_2:

        try:
            is_sentinel: bool = arg in sentinels
        except TypeError: # unhashable arg
            is_sentinel: bool = False

        if is_sentinel:
            return sentinels[arg] # type: ignore
        return func(arg) # type: ignore

    return wrapper

class Channel:
    def __init__(
            self,
            channel_id: str,
            message: str,
            message_condition: Callable[[Video], bool] = lambda video: True
            ) -> None:

        self.channel_id: str = channel_id
        self.message: str = message
        self.message_condition: Callable[[Video | None], bool]\
            = avoid_sentinels(message_condition, {None: False})
            #  return False if None is passed to the condition

        self.videos: list[Video] = list(self.get_recent_videos())

    def get_recent_videos(self, n=20) -> Iterator[Video]:
        youtube_resource: Resource = YOUTUBE.search()
        video_request: HttpRequest = youtube_resource.list(
            part="id",
            type="video",
            order="date",
            channelId=self.channel_id,
            maxResults=n)
        search_response: dict = video_request.execute()
        del youtube_resource, video_request
        for search_result in search_response.get("items", ()):
            if search_result["id"]["kind"] != "youtube#video":
                continue

            video_id = search_result["id"]["videoId"]
            response = YOUTUBE.videos().list(part="snippet", id=video_id).execute()["items"]
            try:
                video_response = response[0]["snippet"]
            except IndexError:
                # this was erroring on videos that were set to private, so i just skip them
                continue
            title = video_response["title"]
            time_published_datetime = datetime.fromisoformat(video_response["publishedAt"])
            yield Video(
                channel=self,
                title=title,
                uploaded_at=time_published_datetime,
                video_id=video_id
            )

def send_messages(video: Video) -> None:
    content: str = video.channel.message.format(**video.__dict__)
    data: dict[str, str] = {
        "content": content
    }

    for recipient, message_url in RECIPIENTS.items():
        _temp = content.replace("\n", r"\n") # no backslash in f-string
        logging.info(f"Sending message {_temp!r} to {recipient}")
        del _temp
        requests.post(message_url, data=data, headers=HEADER)

def write_new_data(channels: list[Channel]) -> None:
    with RECENT_VIDEO_DATA.open("w") as f:
        channels_data: dict[str, list[str]] = {
            channel.channel_id: [video.video_id for video in channel.videos]
            for channel in channels}
        json.dump(channels_data, f, indent=4)

async def make_channel(channel_id: str, channel_data: dict[str, str]) -> Channel:
    message = channel_data.pop("message", "{url}")
    condition_data: str = channel_data.pop('condition', 'True')
    assert not any(x in condition_data for x in ("import", ";", "\n", "\r"))
    condition: Callable[[Video], bool] = eval(f"lambda video: {condition_data}", {}, {})
    return Channel(channel_id, message, condition)

async def main():
    logging.info("running script")

    recent_video_data = RECENT_VIDEO_DATA.read_text()
    if recent_video_data:
        last_uploads_data: dict[str, list[str]] = json.loads(recent_video_data)
    else:
        # empty dictionary so all if x in dict return False 
        last_uploads_data: dict[str, list[str]] = dict()

    channel_data: dict[str, dict[str, str]] = json.loads(CHANNEL_DATA.read_text())
    tasks = (make_channel(channel_id, channel_data)
             for channel_id, channel_data in channel_data.items())
    channels: list[Channel] = await asyncio.gather(*tasks)

    for channel in channels:
        if channel.channel_id not in last_uploads_data:
            logging.info(f"new channel {channel.channel_id} detected")
            continue

        last_uploads: list[str] = last_uploads_data[channel.channel_id]
        for video in channel.videos[:5]:
            if video.video_id in last_uploads:
                continue
            if not channel.message_condition(video):
                continue
            send_messages(video) 

    write_new_data(channels)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as e:
        logging.info(f"{type(e).__name__}: {str(e)}")
