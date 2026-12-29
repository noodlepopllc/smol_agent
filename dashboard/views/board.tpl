%# The live fragment: everything a person watching a run needs, and nothing that never changes.
%# Each section carries a data-sig so app.js can replace only the parts that moved.
<div id="board-root" data-slides="{{total}}" data-refresh="{{refresh_ms}}">

  <section id="summary" class="summary" data-sig="{{sigs['summary']}}">
    <div class="headline">
      <div class="bigcount" title="{{total}} slides planned">
        <strong>{{stats['pct_done']}}%</strong>
        <span>{{progress}} slides done</span>
      </div>
      <div class="gauge" role="img" aria-label="{{stats['pct_done']}} percent of the deck done">
%   for seg in segments:
        <a class="seg {{seg['cls']}}" href="#slide-{{seg['num']}}" title="slide {{'%02d' % seg['num']}} · {{seg['status']}}"></a>
%   end
      </div>
      <ul class="funnel">
%   for f in funnel:
        <li class="{{f['cls']}}"><b>{{f['count']}}</b> {{f['stage']}}<i>{{f['pct']}}%</i></li>
%   end
      </ul>
    </div>

    <div class="tiles">
      <div class="tile"><span>in flight</span><strong>{{stats['active']}}</strong></div>
      <div class="tile"><span>queued</span><strong>{{stats['queued']}}</strong></div>
      <div class="tile{{' alarm' if stats['rejected'] else ''}}"><span>rejected</span><strong>{{stats['rejected']}}</strong></div>
      <div class="tile{{' alarm' if stats['media_missing'] else ''}}"><span>media missing</span><strong>{{stats['media_missing']}}</strong></div>
      <div class="tile{{' alarm' if stats['over_window'] else ''}}"><span>over 15.0s</span><strong>{{stats['over_window']}}</strong></div>
      <div class="tile"><span>run length</span><strong>{{stats['elapsed']}}</strong></div>
      <div class="tile{{' alarm' if (stats['idle_s'] or 0) > 120 and not finished else ''}}"><span>idle</span><strong>{{stats['idle'] or '-'}}</strong></div>
      <div class="tile"><span>artifacts</span><strong>{{stats['artifact_bytes']}}</strong></div>
    </div>

%   if stats['deck']:
    <div class="deckready">
      <div>
        <h2>lightning_talk.mp4 exists</h2>
        <p>{{stats['deck_length']}} of video · {{stats['artifact_bytes']}} produced.
           <a href="{{stats['deck']['url']}}">open the file</a></p>
      </div>
      <video controls preload="metadata" playsinline src="{{stats['deck']['url']}}"></video>
    </div>
%   end
  </section>

  <section id="pipeline" class="pipeline" data-sig="{{sigs['pipeline']}}">
    <div class="rail">
%   for seg in segments:
      <a class="rail-seg {{seg['cls']}}" href="#slide-{{seg['num']}}" data-goto="{{seg['num']}}"
         title="slide {{'%02d' % seg['num']}} · {{seg['status']}}">
        <span class="rail-num">{{'%02d' % seg['num']}}</span>
      </a>
%   end
    </div>
    <ol class="legend">
%   for st in stages:
      <li class="stage-{{st}}">{{stage_label[st]}}</li>
%   end
      <li class="stage-rejected">{{stage_label['rejected']}}</li>
    </ol>
  </section>

  <section id="cards" class="cards" data-sig="{{sigs['cards']}}">
% for s in slides:
    <article class="card {{s['cls']}}" id="slide-{{s['slide_num']}}" data-slide="{{s['slide_num']}}"
             data-status="{{s['status']}}" data-sig="{{s['sig']}}">
      <header class="card-top">
        <a class="num mono" href="#slide-{{s['slide_num']}}">{{s['num']}}</a>
        <h2 class="title">{{s['title'] or 'untitled slide'}}</h2>
        <span class="badge">{{s['stage_label']}}</span>
      </header>

      <div class="card-meta">
        <ol class="steps" title="{{s['status']}}">
%   for i, st in enumerate(stages):
          <li class="{{'on' if i <= s['stage'] else ''}}{{' cur' if i == s['stage'] else ''}}"><span>{{stage_label[st]}}</span></li>
%   end
%   if s['status'] == 'rejected':
          <li class="on cur is-rejected"><span>rejected</span></li>
%   end
        </ol>
        <span class="owner" title="last written by">{{s['owner']}}</span>
        <span class="when mono" title="updated {{s['updated_at_full']}}">{{s['updated_ago']}}</span>
      </div>

%   if s['banner']:
      <p class="banner {{s['banner']['kind']}}"><b>{{'QA' if s['banner']['kind'] == 'qa' else 'rejected'}}</b>{{s['banner']['text']}}</p>
%   end
%   for m in s['media_missing']:
      <p class="banner warn"><b>missing</b>the card names <code class="mono">{{m['path']}}</code> but that file is not on disk</p>
%   end

      <div class="stage-view">
%   if s['video']:
        <video controls preload="metadata" playsinline src="{{s['video']['url']}}"
               aria-label="slide {{s['num']}} render"></video>
%   else:
        <div class="placeholder"><span>no render yet</span><em>{{s['video_file'] or 'nothing rendered at this stage'}}</em></div>
%   end
        <div class="window" title="the 15.0 second slide window">
%   if s['video']:
          <div class="bar video" style="--w:{{s['video_pct']}}%"><i></i><em>shown {{s['video_hms']}} · {{s['video_size']}}</em></div>
%   end
%   if s['audio']:
          <div class="bar audio" style="--w:{{s['audio_pct']}}%"><i></i><em>spoken {{s['audio_hms']}} · {{s['audio_size']}}</em></div>
          <audio controls preload="none" src="{{s['audio']['url']}}" aria-label="slide {{s['num']}} narration"></audio>
%   elif s['audio_claimed']:
          <p class="bar missing"><i></i><em>narration {{s['audio_file']}} is missing</em></p>
%   else:
          <p class="bar idle"><i></i><em>no narration on disk</em></p>
%   end
          <div class="ruler"><span>0s</span><span>5s</span><span>10s</span><span>15s</span></div>
        </div>
      </div>

      <div class="words-block">
        <p class="wordcount">
          <b>{{s['words']}}</b> words · ~{{s['est_speech_s']}}s spoken
%   if s['script_over_limit']:
          <span class="flag" title="scripts run 28-32 words: this one will overrun the window">script too long</span>
%   end
%   if s['over_window']:
          <span class="flag" title="measured longer than the 15.0s window from its own header">over the window</span>
%   end
        </p>
%   if s['narration']:
        <p class="script">&ldquo;{{s['narration']}}&rdquo;</p>
%   else:
        <p class="script dim">no narration written yet</p>
%   end
%   if s['on_image_text']:
        <p class="onscreen">on screen <strong>{{s['on_image_text']}}</strong></p>
%   end
%   if s['cues']:
        <div class="cues" title="cue times measured from the narration by whisper">
          <div class="cue-track">
%     for c in s['cues']:
            <span class="cue{{' bad' if c['missing'] else ''}}" style="--x:{{c['left']}}%"
                  title="{{c['phrase']}}{{ ' — not matched in the audio' if c['missing'] else ''}}"></span>
%     end
          </div>
          <p class="cue-count">{{len(s['cues']) - s['cues_missing']}}/{{len(s['cues'])}} cue times matched</p>
        </div>
%   end
      </div>

%   if s['thumbs'] or s['assets_missing']:
      <div class="assets">
%     for a in s['thumbs']:
        <figure class="thumb{{' alpha' if (a['path'].endswith('.png')) else ''}}">
          <img src="{{a['url']}}" alt="{{a['name']}}" loading="lazy">
          <figcaption class="mono">{{a['name']}}{{' · ' + a['kind'] if a['kind'] else ''}}</figcaption>
        </figure>
%     end
%     for a in s['assets_missing']:
        <figure class="thumb gone"><span>missing</span><figcaption class="mono">{{a['name']}}</figcaption></figure>
%     end
      </div>
%   end

      <details class="rawcard" data-key="card-{{s['slide_num']}}">
        <summary>what the agents see</summary>
        <pre class="mono">{{json_dumps({k: s[k] for k in ('slide_num', 'visual_type', 'status', 'assigned_to', 'title', 'narration', 'on_image_text', 'audio_file', 'video_file', 'qa_notes', 'feedback', 'assets', 'cues')})}}</pre>
      </details>
    </article>
% end
  </section>

  <section id="feed" class="feed" data-sig="{{sigs['feed']}}">
    <header class="feed-head">
      <h2>event log <span class="dim">{{len(events)}} rows</span></h2>
      <div class="feed-tools">
        <input id="q" type="search" placeholder="filter: qa_fail, rejected, ken burns…" autocomplete="off">
        <select id="fSlide" title="filter by slide">
          <option value="">all slides</option>
          <option value="deck">deck-level</option>
%   for n in range(1, total + 1):
          <option value="{{n}}">slide {{n}}</option>
%   end
        </select>
        <select id="fType" title="filter by event type">
          <option value="">all types</option>
%   for t in filters['types']:
          <option value="{{t}}">{{t}}</option>
%   end
        </select>
        <a class="more" id="older" href="?events=2000" title="read further back in the log">older</a>
      </div>
    </header>
    <table class="log">
      <thead><tr><th>time</th><th>where</th><th>agent</th><th>event</th><th>message</th></tr></thead>
      <tbody>
%   for e in events:
        <tr class="{{e['cls']}}" data-slide="{{e['slide_num'] if e['slide_num'] is not None else 'deck'}}"
            data-agent="{{e['agent']}}" data-type="{{e['event_type']}}"
            data-text="{{(e['where'] + ' ' + e['agent'] + ' ' + e['event_type'] + ' ' + e['message']).lower()}}">
          <td class="mono">{{e['time']}}</td>
          <td>
%     if e['slide_num'] is not None:
            <a class="goto mono" href="#slide-{{e['slide_num']}}" data-goto="{{e['slide_num']}}">{{e['where']}}</a>
%     else:
            <span class="dim mono">deck</span>
%     end
          </td>
          <td class="mono">{{e['agent']}}</td>
          <td><span class="tag">{{e['event_type']}}</span></td>
          <td class="msg">{{e['message']}}</td>
        </tr>
%   end
      </tbody>
    </table>
  </section>
</div>
