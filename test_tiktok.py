
from TikTokLive import TikTokLiveClient
from TikTokLive.events import ConnectEvent, CommentEvent

username = input("Enter TikTok username (without @): ")

client = TikTokLiveClient(unique_id=username)


@client.on(ConnectEvent)
async def on_connect(event: ConnectEvent):
    print(f"CONNECTED to @{event.unique_id}")
    print("Waiting for comments...")


@client.on(CommentEvent)
async def on_comment(event: CommentEvent):
    print(f"{event.user.nickname}: {event.comment}")


if __name__ == "__main__":
    print("Starting TikTok LIVE connection...")
    client.run()
