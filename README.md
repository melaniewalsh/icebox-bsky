# Code for @sosweetbot

We have retweeted

the plums

that were in

your tweet


Forgive us

They were so easy

To capture

And retweet

[See the bot in action!](http://twitter.com/sosweetbot)

## Bluesky version

`sosweet_bluesky.py` does the same for Bluesky, and also
checks alt text on images, videos, and GIFs. It needs only Python 3.

Preview what it would repost (no account needed):

    python3 sosweet_bluesky.py

To run it for free on GitHub Actions, add `BLUESKY_HANDLE` and `BLUESKY_APP_PASSWORD`
under Settings > Secrets and variables > Actions. `.github/workflows/bluesky.yml`
then reposts new riffs twice an hour.
