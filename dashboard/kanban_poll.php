<?php
/**
 * Read-only view of kanban.db for a status page or a terminal.
 *
 * The pipeline keeps its live state in SQLite (WAL mode) precisely so this can poll while a
 * run is writing: a read-only connection never blocks the agents and never sees a torn write.
 * The events table is the append-only log -- slide_num is NULL for run-level entries such as
 * the final stitch.
 *
 * Terminal:
 *   php dashboard/kanban_poll.php                     progress table + latest events
 *   php dashboard/kanban_poll.php --db=run/kanban.db  a board in another directory
 *   php dashboard/kanban_poll.php --json              machine-readable, one snapshot
 *   php dashboard/kanban_poll.php --watch=2           refresh until the deck is done
 *
 * Browser -- run it as a router, then open http://localhost:9000/ :
 *   php -S localhost:9000 dashboard/kanban_poll.php
 * There the options come from the query string: /?json=1, /?db=run/kanban.db, /?events=200
 *
 * Under php -S there is no command line: $argc/$argv are unset, getopt() returns false, and the
 * STDERR/STDOUT constants do not exist. So options and errors both go through the SAPI check
 * below rather than assuming a terminal.
 */

declare(strict_types=1);

const STAGES = ['todo', 'assets_ready', 'audio_ready', 'rendered', 'qa_review', 'done'];
const COLUMNS = 28;
const FALLBACK_REFRESH = 2.0;

$isWeb = PHP_SAPI !== 'cli';

// A terminal must see no error text on stdout (--json is piped straight into a browser), but a
// browser sees only the response body -- routing its errors to stderr would give a blank page.
ini_set('display_errors', $isWeb ? '1' : 'stderr');
error_reporting(E_ALL);

if ($isWeb) {
    // Router mode still has to serve real files it did not generate (favicon.ico, an export).
    $requested = __DIR__ . '/' . ltrim(str_replace('\\', '/', (string) parse_url((string) ($_SERVER['REQUEST_URI'] ?? ''), PHP_URL_PATH)), '/');
    if (is_file($requested) && realpath($requested) !== realpath(__FILE__)) {
        return false;
    }
}

/** Options: the command line in a terminal, the query string under php -S. */
function readOptions(bool $isWeb): array
{
    if ($isWeb) {
        $options = [];
        foreach (['db', 'json', 'watch', 'events'] as $key) {
            if (isset($_GET[$key])) {
                $options[$key] = $_GET[$key] === '' ? '1' : $_GET[$key];
            }
        }
        return $options;
    }
    // getopt() returns false whenever argc/argv are unavailable, so never index its result blind.
    $options = getopt('h', ['db::', 'json', 'watch::', 'events::', 'help']);
    return is_array($options) ? $options : [];
}

/** Report a failure where the caller's audience can see it, then stop with a nonzero status. */
function bail(string $message, bool $isWeb, int $status = 2): never
{
    if ($isWeb) {
        http_response_code(503);
        echo '<!doctype html><meta charset="utf-8"><title>kanban</title><pre>',
            htmlspecialchars($message), '</pre>';
        exit;
    }
    if (defined('STDERR')) {
        fwrite(STDERR, $message . "\n");
    } else {
        error_log($message);
    }
    exit($status);
}

$options = readOptions($isWeb);
if (!$isWeb && (isset($options['h']) || isset($options['help']))) {
    fwrite(STDERR, "usage: kanban_poll.php [--db=PATH] [--json] [--watch[=SECS]] [--events=N]\n");
    fwrite(STDERR, "   or: php -S localhost:9000 dashboard/kanban_poll.php   (then browse to it)\n");
    exit(0);
}

// The server's working directory is wherever whoever started it happened to be, so default to
// the board inside this checkout rather than trusting the cwd.
$db = null;
if (isset($options['db']) && is_string($options['db']) && $options['db'] !== '') {
    // An asked-for board that is missing must be an error: quietly showing a different deck
    // would put wrong numbers on a status page that someone is trusting.
    $db = realpath($options['db']);
    if ($db === false || !is_file($db)) {
        bail('no board at ' . $options['db'], $isWeb);
    }
} else {
    foreach ([dirname(__DIR__) . '/run/kanban.db', 'run/kanban.db'] as $candidate) {
        $found = realpath($candidate);
        if ($found !== false && is_file($found)) {  // the deck being watched
            $db = $found;
            break;
        }
    }
}
if ($db === null) {
    bail("no board at " . dirname(__DIR__) . '/run/kanban.db' . "\n" .
         'start the pipeline once, or pass --db=PATH (in a browser: /?db=PATH)', $isWeb);
}

$asJson = isset($options['json']);
$events = (int) ($options['events'] ?? ($asJson ? 40 : 10));
$refresh = null;
if (array_key_exists('watch', $options)) {
    $refresh = is_string($options['watch']) && $options['watch'] !== ''
        ? max(0.5, (float) $options['watch'])
        : FALLBACK_REFRESH;
}
if ($isWeb && !$asJson) {
    $refresh ??= FALLBACK_REFRESH;  // the page reloads itself, one snapshot per request
}
$loop = $isWeb ? null : $refresh;  // an HTTP request must never be held open in a loop

// PHP 8.5 moved the SQLite open constants and option onto Pdo\Sqlite; older builds only have
// the PDO:: ones. Resolving them at runtime keeps this working on either without deprecation
// noise, which would otherwise be mixed into --json output.
$flags = defined('Pdo\Sqlite::OPEN_READONLY') ? constant('Pdo\Sqlite::OPEN_READONLY')
    : (defined('PDO::SQLITE_OPEN_READONLY') ? constant('PDO::SQLITE_OPEN_READONLY') : 0x00000001);
$flagOption = defined('Pdo\Sqlite::ATTR_OPEN_FLAGS') ? constant('Pdo\Sqlite::ATTR_OPEN_FLAGS')
    : (defined('PDO::SQLITE_ATTR_OPEN_FLAGS') ? constant('PDO::SQLITE_ATTR_OPEN_FLAGS') : 10000);

try {
    // READONLY is the whole point: this process must never take the write lock, and it should
    // fail loudly rather than silently create or recover a database underneath a live run.
    $pdo = new PDO('sqlite:' . $db, null, null, [
        PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
        $flagOption => $flags,
    ]);
} catch (PDOException $e) {
    bail("cannot open {$db} read-only: {$e->getMessage()}\n" .
         'if the last run was killed mid-write, run the pipeline once to recover the WAL',
         $isWeb, 3);
}
$pdo->exec('PRAGMA busy_timeout = 5000');

function readBoard(PDO $pdo, int $eventLimit): array
{
    $slides = $pdo->query(
        'SELECT slide_num, title, visual_type, status, assigned_to, audio_file, video_file,
                assets_json, cues_json, qa_notes, feedback, updated_at
         FROM slides ORDER BY slide_num'
    )->fetchAll(PDO::FETCH_ASSOC);

    $totals = array_fill_keys(STAGES, 0);
    $totals['rejected'] = 0;
    foreach ($pdo->query('SELECT status, COUNT(*) n FROM slides GROUP BY status') as $row) {
        $totals[(string) $row['status']] = (int) $row['n'];
    }

    $events = $pdo->query(
        'SELECT id, slide_num, agent, event_type, message, created_at
         FROM events ORDER BY id DESC LIMIT ' . max(1, $eventLimit)
    )->fetchAll(PDO::FETCH_ASSOC);

    return [
        'generated_at' => date('c'),
        'database' => (string) $pdo->query('PRAGMA database_list')->fetch()[2],
        'totals' => $totals,
        'total' => array_sum($totals),
        'progress' => $totals['done'] . '/' . array_sum($totals),
        'slides' => $slides,
        'events' => array_reverse($events),
    ];
}

function bar(string $status): string
{
    $stage = array_search($status, STAGES, true);
    if ($stage === false) {  // rejected sits outside the left-to-right flow
        return str_repeat('!', COLUMNS);
    }
    $filled = (int) round(($stage + 1) / count(STAGES) * COLUMNS);
    return str_repeat('#', $filled) . str_repeat('.', COLUMNS - $filled);
}

function renderText(array $b): string
{
    $out = [];
    $out[] = 'Lightning talk production  ' . $b['progress'] . ' done   (' . $b['generated_at'] . ')';
    $out[] = str_repeat('-', 100);
    $out[] = sprintf('%4s  %-13s  %s  %-15s  %s', '#', 'stage', 'progress', 'owner', 'notes');
    foreach ($b['slides'] as $s) {
        $assets = json_decode($s['assets_json'] ?: '[]', true) ?: [];
        $notes = [];
        if ($s['status'] === 'rejected') {
            $notes[] = 'REJECTED: ' . ($s['feedback'] ?: $s['qa_notes']);
        } elseif ($s['qa_notes'] !== '') {
            $notes[] = $s['qa_notes'];
        }
        if ($assets) {
            $notes[] = count($assets) . ' asset(s)';
        }
        $out[] = sprintf(
            '%4d  %-13s  %s  %-15s  %s',
            (int) $s['slide_num'],
            $s['status'],
            bar($s['status']),
            $s['assigned_to'] !== '' ? $s['assigned_to'] : ($s['status'] === 'done' ? 'done' : 'unassigned'),
            substr(implode('; ', $notes), 0, 44)
        );
    }
    $byStage = [];
    foreach ($b['totals'] as $stage => $n) {
        if ($n > 0) {
            $byStage[] = $stage . '=' . $n;
        }
    }
    $out[] = str_repeat('-', 100);
    $out[] = 'by stage: ' . implode('   ', $byStage);
    $out[] = '';
    $out[] = 'latest events';
    foreach (array_slice($b['events'], -12) as $e) {
        $out[] = sprintf(
            '  %s  %-9s %-15s %-14s %s',
            substr((string) $e['created_at'], 11, 8),
            $e['slide_num'] === null ? 'deck' : 'slide ' . $e['slide_num'],
            $e['agent'] !== '' ? $e['agent'] : '-',
            $e['event_type'],
            $e['message']
        );
    }
    return implode("\n", $out);
}

function renderHtml(string $text, ?float $refresh, string $db): string
{
    $meta = $refresh === null ? '' : '<meta http-equiv="refresh" content="' . (int) max(1, round($refresh)) . '">';
    return '<!doctype html><html><head><meta charset="utf-8">' . $meta
        . '<title>Lightning talk production</title><style>'
        . 'body{background:#0B1020;color:#F2F5FA;font:13px/1.45 ui-monospace,Consolas,monospace;margin:18px}'
        . 'a{color:#8FA0C4}</style></head><body><pre>' . htmlspecialchars($text) . '</pre>'
        . '<p><a href="?json=1">json</a> &middot; <a href="?events=200">more events</a> &middot; '
        . htmlspecialchars($db) . '</p></body></html>';
}

do {
    try {
        $board = readBoard($pdo, $events);
    } catch (PDOException $e) {
        bail('read failed: ' . $e->getMessage(), $isWeb, 4);
    }
    $finished = $board['total'] > 0 && $board['totals']['done'] === $board['total'];
    if ($asJson) {
        if ($isWeb) {
            header('Content-Type: application/json');
        }
        echo json_encode($board, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES) . "\n";
    } elseif ($isWeb) {
        header('Content-Type: text/html; charset=utf-8');
        echo renderHtml(renderText($board), $finished ? null : $refresh, $db);
    } else {
        echo renderText($board) . "\n";
    }
    if ($finished) {
        break;  // deck is finished; nothing left to watch
    }
    if ($loop !== null) {
        usleep((int) ($loop * 1000000));
    }
} while ($loop !== null);
