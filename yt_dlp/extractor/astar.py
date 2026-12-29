import random
import re
import time
import urllib.parse

from .common import InfoExtractor
from ..networking import Request
from ..utils import (
    ExtractorError,
    clean_html,
    float_or_none,
    int_or_none,
    js_to_json,
    unescapeHTML,
    url_or_none,
)


class AstarIE(InfoExtractor):
    IE_NAME = 'astar'
    IE_DESC = 'AniStar'
    _PAGE_RE = r'/(?:[\w-]+/)*(?P<id>\d+)-[^/?#]+\.html(?:\?[^#]*)?'
    _EP_RE = r'(?:(?P<last>last)|(?P<ep>\d+(?:\.\d+)?)(?:-(?P<ep_end>\d+(?:\.\d+)?))?)'
    _VALID_URL = [
        rf'astar:(?P<id>\d+)(?::{_EP_RE})?$',
        # The fragment is this plugin's own syntax, so any domain is fine here
        rf'https?://[^/?#]+{_PAGE_RE}#(?:ep={_EP_RE}|media=(?P<media>\d+)|all)$',
        rf'https?://(?:[\w-]+\.)*(?:astar|anistar)\.[a-z]+{_PAGE_RE}(?:#.*)?$',
    ]
    # v1.astar.pw is what the site itself advertises as its current address
    _MIRRORS = ('https://v1.astar.pw', 'https://v17.astar.bz')
    _TESTS = [{
        'url': 'https://v17.astar.bz/13133-istoriya-devyatihvostogo-lisa-nachalo-sudby-gumihodyeon-yeonui-sijag-tale-of-the-nine-tailed-the-beginning-of-love.html#ep=4',
        'info_dict': {
            'id': '61981',
            'ext': 'mp4',
            'title': r're:История девятихвостого лиса: Начало судьбы .+ - Серия 4$',
            'series': r're:История девятихвостого лиса: Начало судьбы ',
            'series_id': '13133',
            'episode': 'Серия 4',
            'episode_number': 4,
            'duration': 1758.72,
            'thumbnail': r're:https?://.+/poster\.jpg',
        },
    }, {
        'url': 'astar:13133',
        'info_dict': {
            'id': '13133',
            'title': r're:История девятихвостого лиса: Начало судьбы ',
        },
        'playlist_mincount': 4,
    }, {
        # Includes the special episode 4.5
        'url': 'astar:11062:4-5',
        'info_dict': {
            'id': '11062',
            'title': 'Псайрен / Psyren',
        },
        'playlist_count': 3,
    }, {
        # Only movies, no numbered episodes
        'url': 'astar:10464:last',
        'info_dict': {
            'id': '61982',
            'ext': 'mp4',
            'title': str,
            'series': str,
            'series_id': '10464',
            'episode': str,
            'duration': float,
            'thumbnail': r're:https?://.+/poster\.jpg',
        },
    }, {
        'url': 'https://v17.astar.bz/11062-psayren-psyren.html#ep=last',
        'only_matching': True,
    }, {
        'url': 'astar:11062:4.5',
        'only_matching': True,
    }, {
        'url': 'https://v17.astar.bz/11062-psayren-psyren.html',
        'only_matching': True,
    }, {
        'url': 'https://example.com/11062-psayren-psyren.html#media=61418',
        'only_matching': True,
    }]
    _PLAYER_RE = r'["\'](?P<path>/test/player2/videoas[^"\'?]*\.php\?id=\d+&(?:amp;)?hash=[^"\']+)'

    @classmethod
    def _extract_from_webpage(cls, url, webpage):
        # Called by the generic extractor for pages on domains nobody has heard of
        page_url = urllib.parse.urldefrag(url).url
        if re.search(cls._PLAYER_RE, webpage) and cls.suitable(f'{page_url}#all'):
            yield cls.url_result(f'{page_url}#all', cls)
            raise cls.StopExtraction

    _is_first_video = True

    def _pause(self):
        """Seconds to wait before downloading the current video"""
        value = self._configuration_arg('sleep', ['5-10'])[0]
        mobj = re.fullmatch(r'(\d+(?:\.\d+)?)(?:-(\d+(?:\.\d+)?))?', value)
        if not mobj:
            raise ExtractorError(f'Cannot understand sleep={value}, use sleep=10 or sleep=5-10', expected=True)
        pause = random.uniform(float(mobj.group(1)), float(mobj.group(2) or mobj.group(1)))
        # The extractor object lives as long as the yt-dlp run
        is_first, self._is_first_video = self._is_first_video, False
        return 0 if is_first else pause

    def _open_page(self, series_id, url):
        """Returns (page URL, page), trying the given address first and then the mirrors"""
        mirrors = [
            *self._configuration_arg('mirror', casesense=True),
            self.cache.load('astar', 'mirror'),
            *self._MIRRORS,
        ]
        candidates = [url] if url else []
        candidates += [f'{m.rstrip("/")}/{series_id}-x.html' for m in mirrors if m]
        tried = set()
        for candidate in candidates:
            host = urllib.parse.urlparse(candidate).netloc
            if host in tried:
                continue
            tried.add(host)
            res = self._download_webpage_handle(
                candidate, series_id, f'Downloading webpage from {host}',
                f'{host} does not work', fatal=False)
            if not res:
                continue
            webpage, urlh = res
            if re.search(self._PLAYER_RE, webpage):
                page_url = urllib.parse.urldefrag(urlh.url).url
                parts = urllib.parse.urlparse(page_url)
                self.cache.store('astar', 'mirror', f'{parts.scheme}://{parts.netloc}')
                return page_url, webpage
            if self._og_search_property('site_name', webpage, default=None) == 'AniStar':
                raise ExtractorError(f'{host} has no player on the page of series {series_id}', expected=True)
            # Not a warning: the next mirror usually works
            if '__js_p_=' in (urlh.headers.get('Set-Cookie') or ''):
                self.to_screen(f'{series_id}: {host} wants a browser check, trying another mirror')
            else:
                self.to_screen(f'{series_id}: {host} is not AniStar, trying another mirror')
        raise ExtractorError(
            f'Series {series_id} was not found on {", ".join(tried)}. If the site has moved, pass its new '
            'address: --extractor-args "astar:mirror=https://..."', expected=True)

    def _probe_mp4(self, url, media_id, label, headers):
        """Real resolution, size and codecs from the MP4 header: the site's "720" can be 1080p"""
        urlh = self._request_webpage(
            Request(url, headers={**headers, 'Range': 'bytes=0-262143'}), media_id,
            f'Reading {label} video header', 'Unable to read video header', fatal=False)
        if not urlh:
            return {}
        try:
            data = urlh.read(262144)
        except Exception as e:
            self.report_warning(f'Unable to read video header: {e}', media_id)
            return {}
        finally:
            urlh.close()

        def integer(start, size=4):
            return int.from_bytes(data[start:start + size], 'big')

        info = {'filesize': int_or_none(self._search_regex(
            r'/(\d+)$', urlh.headers.get('Content-Range') or '', 'size', default=None))}
        for mobj in re.finditer(b'tkhd', data):
            end = mobj.start() - 4 + integer(mobj.start() - 4)
            width, height = integer(end - 8, 2), integer(end - 4, 2)
            if end <= len(data) and width and height:
                info.update({'width': width, 'height': height})
                break
        mvhd = data.find(b'mvhd')
        if mvhd > 0:
            if data[mvhd + 4]:
                timescale, duration = integer(mvhd + 24), integer(mvhd + 28, 8)
            else:
                timescale, duration = integer(mvhd + 16), integer(mvhd + 20)
            if timescale and duration:
                info['duration'] = duration / timescale
                if info['filesize']:
                    info['tbr'] = info['filesize'] * 8 / info['duration'] / 1000
        avc = re.search(rb'avcC\x01(.{3})', data, re.DOTALL)
        if avc:
            info['vcodec'] = f'avc1.{avc.group(1).hex()}'
        elif b'hvcC' in data:
            info['vcodec'] = 'hevc'
        if b'mp4a' in data:
            info['acodec'] = 'mp4a'
        return info

    def _formats(self, item, page_url, media_id, episode):
        formats, seen, probed, duration = [], set(), {}, None
        headers = {'Referer': page_url}
        # files_mp4: plain MP4; files / files_as: the same video, mostly as HLS
        for key in ('files_mp4', 'files', 'files_as'):
            for source in item.get(key) or []:
                url = url_or_none(source.get('file'))
                if not url or url in seen:
                    continue
                seen.add(url)
                label = source.get('title')
                common = {'height': int_or_none(label), 'format_note': episode}
                if key == 'files_mp4':
                    probed[label] = self._probe_mp4(url, media_id, label, headers)
                    duration = probed[label].pop('duration', None) or duration
                    formats.append({
                        'url': url,
                        'format_id': f'mp4-{label}',
                        'ext': 'mp4',
                        'http_headers': headers,
                        'source_preference': 1,
                        **common,
                        **probed[label],
                    })
                elif '.m3u8' in url:
                    same_video = {k: v for k, v in probed.get(label, {}).items() if k != 'filesize'}
                    for fmt in self._extract_m3u8_formats(
                            url, media_id, 'mp4', m3u8_id=f'hls-{label}',
                            headers=headers, fatal=False):
                        fmt.setdefault('http_headers', {}).update(headers)
                        formats.append({
                            **common, **same_video,
                            **{k: v for k, v in fmt.items() if v is not None},
                        })
        return formats, duration

    def _real_extract(self, url):
        groups = self._match_valid_url(url).groupdict()
        series_id, last, ep, ep_end, media = (groups.get(k) for k in ('id', 'last', 'ep', 'ep_end', 'media'))
        page_url, fragment = urllib.parse.urldefrag(url)
        if not (last or ep or media) and re.match(r'(?:ep|media)=', fragment):
            raise ExtractorError(f'Cannot understand #{fragment}, use #ep=3, #ep=2-5 or #ep=last', expected=True)
        page_url, webpage = self._open_page(
            series_id, None if url.startswith('astar:') else page_url)

        series = clean_html(self._search_regex(
            r'(?s)<h1[^>]*>(.+?)</h1>', webpage, 'title', default=None)) or self._html_extract_title(webpage)
        # videoas_p2p_new.php is the variant that lists direct MP4 links
        player_path = re.sub(
            r'videoas[^?]*\.php', 'videoas_p2p_new.php',
            unescapeHTML(self._search_regex(self._PLAYER_RE, webpage, 'player URL', group='path')))
        player = self._download_webpage(
            urllib.parse.urljoin(page_url, player_path), series_id,
            'Downloading player', headers={'Referer': page_url})
        items = self._search_json(
            r'var\s+playlst\s*=', player, 'episodes', series_id,
            contains_pattern=r'\[(?s:.+)\]', end_pattern=r';\s*</script>',
            transform_source=js_to_json)

        def number(item):
            # "Фильм 1" (movie) is deliberately not episode 1
            return float_or_none(self._search_regex(
                r'(?i)сери[яи]\s*(\d+(?:\.\d+)?)', item.get('title') or '', 'episode number', default=None))

        if not media:
            if last and items:
                # The highest number, not the end of the list: that can be a movie.
                # Without numbered episodes (e.g. only movies) it is the end of the list
                items = [max(reversed(items), key=lambda i: number(i) or 0)]
            elif ep:
                start, end = float(ep), float(ep_end or ep)
                items = [i for i in items if number(i) is not None and start <= number(i) <= end]
                if not items:
                    raise ExtractorError(
                        f'There is no episode {ep}{f"-{ep_end}" if ep_end else ""} on this page', expected=True)
            if len(items) != 1 or not (last or ep) or ep_end:
                # Entries re-open the page, so links are fresh however long the queue is
                return self.playlist_result([
                    self.url_result(
                        f'{page_url}#media={i["media_id"]}', AstarIE, i['media_id'],
                        f'{series} - {(i.get("title") or "").strip()}')
                    for i in items], series_id, series)
            media = items[0]['media_id']

        item = next((i for i in items if i.get('media_id') == media), None)
        if not item:
            raise ExtractorError(f'There is no video {media} on this page', expected=True)

        episode = (item.get('title') or '').strip()
        ep_number = number(item)
        formats, duration = self._formats(item, page_url, media, episode)
        pause = self._pause()
        if pause:
            # Same as for YouTube: yt-dlp itself sleeps until then, and only if it really downloads
            for fmt in formats:
                fmt['available_at'] = int(time.time() + pause) + 1
        return {
            'id': media,
            'title': f'{series} - {episode}',
            'series': series,
            'series_id': series_id,
            'episode': episode,
            'episode_number': int(ep_number) if ep_number is not None and ep_number.is_integer() else None,
            'thumbnail': url_or_none(item.get('image')),
            'duration': duration,
            'webpage_url': f'{page_url}#media={media}',
            'formats': formats,
        }
