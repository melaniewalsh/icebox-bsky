#! /usr/bin/env python3
"""
@sosweetbot for Bluesky: finds "This Is Just To Say" riffs and reposts them.
Looks at the text of each post and at the alt text of its images, videos, and GIFs.

    python3 sosweet_bluesky.py                 # preview: print matches, repost nothing
    python3 sosweet_bluesky.py --hours 168     # preview the last week
    python3 sosweet_bluesky.py --post          # really repost

Posting needs two environment variables: BLUESKY_HANDLE and BLUESKY_APP_PASSWORD
(an app password from Settings > Privacy and Security, not the main password).
Standard library only, nothing to install.
"""

import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

SEARCH_HOST = "https://api.bsky.app"
LOGIN_HOST = "https://bsky.social"

# Same queries as the Twitter bot. Quotation marks ask Bluesky for the exact phrase.
QUERIES = ['"this is just to say"', '"so sweet and so cold"', '"which you were probably"',
           "plums icebox", "plums ice box", "plum icebox", "plum ice box",
           "William Carlos Williams plums", "William Carlos Williams plum",
           # From Melanie's Bluesky feed
           '"and which you were" forgive', "eaten icebox", "ate icebox", "eat icebox",
           'eaten "ice box"', 'ate "ice box"', 'eat "ice box"']

# Handles to ignore, e.g. "someplumbot.bsky.social". Accounts that label
# themselves as bots are skipped automatically.
BLOCKED = {"yokoonobot.bsky.social", "chrisrabalais.bsky.social"}


def is_wcw(text):
    """
    Determines whether or not the post is a William Carlos Williams parody.
    Same rules as is_wcw() in sosweet.py, plus the ones from Melanie's Bluesky feed.
    """
    text = ' '.join(text.lower().split())  # Remove capital letters and excess whitespace/linebreaks
    if 'which you were probably' in text:  # Parodies of the form
        return True
    if 'plum' in text and ('icebox' in text or 'ice box' in text):  # Parodies of the content
        return True
    if 'plum' in text and 'william carlos williams' in text:  # Mentions of WCW
        return True
    if 'this is just to say' in text and any(
            p in text for p in ('that were in', 'that was', 'and which', 'forgive', 'and so')):
        return True
    if re.search(r'and which ?you ?were.*?forgive ?me', text):
        return True
    # Eating from the icebox, no plums; needs a phrase from the poem too, to skip ordinary food posts
    if re.search(r'\b(eat|eaten|ate)\b', text) and re.search(r'\bice ?box\b', text) and any(
            p in text for p in ('that was in', 'that were in', 'and which', 'forgive')):
        return True
    # Skip people quoting Florence and the Machine
    return 'so sweet and so cold' in text and 'the arms of the ocean' not in text


def alt_texts(embed):
    """
    Collect the alt text of every image, video, or GIF attached to a post, however
    deeply it's nested. GIFs keep theirs in a description starting with "Alt:".
    """
    if isinstance(embed, list):
        return [alt for item in embed for alt in alt_texts(item)]
    if not isinstance(embed, dict):
        return []
    found = []
    for key, value in embed.items():
        if isinstance(value, str):
            if value and (key == 'alt' or (key == 'description' and value.lower().startswith('alt:'))):
                found.append(value)
        else:
            found += alt_texts(value)
    return found


def full_text(post):
    """The post's own words plus its alt text."""
    record = post['record']
    return '\n'.join([record.get('text', '')] + alt_texts(record.get('embed')))


def is_bot(author):
    """Bluesky accounts can label themselves as bots; this replaces most of the old blocklist."""
    return author['handle'] in BLOCKED or any(
        label['val'] == 'bot' and not label.get('neg') for label in author.get('labels', []))


def call(host, method, params=None, body=None, token=None, retry=None):
    """
    Make one Bluesky API request. Reads are retried, because Bluesky's search drops
    connections now and then. Writes aren't unless retry=True, so a timeout can't cause a double repost;
    the next run picks up anything missed.
    """
    url = f"{host}/xrpc/{method}" + (f"?{urlencode(params)}" if params else "")
    headers = {"Content-Type": "application/json", "User-Agent": "sosweetbot"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    if retry is None:
        retry = body is None
    attempts = 6 if retry else 1
    for attempt in range(attempts):
        try:
            with urlopen(Request(url, data=data, headers=headers), timeout=20) as response:
                return json.load(response)
        except HTTPError as error:
            if attempt == attempts - 1 or error.code not in (429, 500, 502, 503, 504):
                raise RuntimeError(f"{method}: {error.code} {error.read().decode()[:300]}") from error
        except (OSError, HTTPException) as error:  # Any dropped or failed connection
            if attempt == attempts - 1:
                raise RuntimeError(f"{method}: {error}") from error
        time.sleep(min(2 ** attempt, 8))


def find_posts(since):
    """Run every query and return matching posts, oldest first, without duplicates."""
    def search(query):
        try:
            return call(SEARCH_HOST, "app.bsky.feed.searchPosts",
                        {"q": query, "sort": "latest", "limit": 100, "since": since})["posts"]
        except RuntimeError as error:  # One failed search shouldn't stop the others
            print(f"Search for {query} failed: {error}", file=sys.stderr)

    with ThreadPoolExecutor(3) as pool:
        results = [found for found in pool.map(search, QUERIES) if found is not None]
    if not results:
        sys.exit("Every search failed; Bluesky may be down.")
    posts = {post['uri']: post for found in results for post in found}
    return sorted((p for p in posts.values()
                   if p['indexedAt'] >= since and is_wcw(full_text(p)) and not is_bot(p['author'])),
                  key=lambda p: p['indexedAt'])


def past_reposts(host, did, since):
    """Ask Bluesky what we've reposted, so the bot needs no database of its own."""
    reposts, cursor = {}, None
    while True:
        params = {"repo": did, "collection": "app.bsky.feed.repost", "limit": 100}
        if cursor:
            params["cursor"] = cursor
        page = call(host, "com.atproto.repo.listRecords", params)
        for record in page['records']:
            reposts.setdefault(record['value']['subject']['uri'], record)
        cursor = page.get('cursor')
        # Newest first: a post from inside the window can't have been reposted before it
        if not cursor or not page['records'] or page['records'][-1]['value']['createdAt'] < since:
            return reposts


def missing_reposts(did, reposts):
    """
    Find reposts that were saved but never showed up on our profile, so they can be redone.
    Each is redone only once, so nobody gets repeated notifications.
    """
    try:
        page = call(SEARCH_HOST, "app.bsky.feed.getAuthorFeed", {"actor": did, "limit": 100})
    except RuntimeError as error:
        print(f"Could not check the profile for missing reposts: {error}", file=sys.stderr)
        return set()
    shown = {item['post']['uri']: item['reason']['indexedAt'] for item in page['feed']
             if item.get('reason', {}).get('$type') == 'app.bsky.feed.defs#reasonRepost'}
    if not shown:  # An empty profile more likely means a Bluesky problem than all of them missing
        return set()
    # If the profile has more pages, only judge reposts recent enough to be on this one
    oldest = min(shown.values()) if page.get('cursor') else ''
    # Give Bluesky an hour to show a new repost
    newest = timestamp(datetime.now(timezone.utc) - timedelta(hours=1))
    return {uri for uri, record in reposts.items()
            if uri not in shown and not record['value'].get('redone')
            and oldest < record['value']['createdAt'] < newest}


def timestamp(when):
    return when.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def main():
    parser = argparse.ArgumentParser(description="Repost William Carlos Williams riffs on Bluesky")
    parser.add_argument('--post', action='store_true', help="really repost (default: preview only)")
    parser.add_argument('--hours', type=float, default=72, help="how far back to look (default: 72)")
    args = parser.parse_args()

    handle, password = os.environ.get('BLUESKY_HANDLE'), os.environ.get('BLUESKY_APP_PASSWORD')
    if args.post and not (handle and password):
        sys.exit("Set BLUESKY_HANDLE and BLUESKY_APP_PASSWORD to post.")

    since = timestamp(datetime.now(timezone.utc) - timedelta(hours=args.hours))
    posts = find_posts(since)

    if args.post and posts:
        session = call(LOGIN_HOST, "com.atproto.server.createSession",
                       body={"identifier": handle, "password": password}, retry=True)  # Safe to repeat
        did, token = session['did'], session['accessJwt']
        reposts = past_reposts(LOGIN_HOST, did, since)
        missing = missing_reposts(did, reposts)
        posts = [p for p in posts if p['author']['did'] != did
                 and (p['uri'] not in reposts or p['uri'] in missing)]

    failures = 0
    for post in posts:
        author, post_id = post['author']['handle'], post['uri'].split('/')[-1]
        print(f"https://bsky.app/profile/{author}/post/{post_id}\n{full_text(post)}\n")
        if args.post:
            record = {"$type": "app.bsky.feed.repost",
                      "subject": {"uri": post['uri'], "cid": post['cid']}}
            try:
                if post['uri'] in missing:  # Undo the old repost first
                    print("(redoing: this repost never showed up on the profile)\n")
                    call(LOGIN_HOST, "com.atproto.repo.deleteRecord", token=token, retry=True, body={
                        "repo": did, "collection": "app.bsky.feed.repost",
                        "rkey": reposts[post['uri']]['uri'].split('/')[-1]})
                    record["redone"] = True  # Our own note, so it's never redone twice
                record["createdAt"] = timestamp(datetime.now(timezone.utc))
                call(LOGIN_HOST, "com.atproto.repo.createRecord", token=token, body={
                    "repo": did, "collection": "app.bsky.feed.repost", "record": record})
            except RuntimeError as error:  # Keep going if one repost fails
                failures += 1
                print(f"Could not repost: {error}", file=sys.stderr)

    print(f"{len(posts) - failures} {'reposted' if args.post else 'found (preview only, nothing reposted)'}")
    if failures:
        sys.exit(1)


if __name__ == '__main__':
    main()
