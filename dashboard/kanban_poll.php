<?php
/**
 * Read-only view of run/kanban.db for a status page or a terminal.
 *
 * The pipeline keeps its live state in SQLite (WAL mode) precisely so this can poll while a
 * run is writing: a read-only connection never blocks the agents and never sees a torn write.
 * The events table is the append-only log -- slide_num is NULL for run-level entries such as
 * the final stitch.
 *
 *   php dashboard/kanban_poll.php                     progress table + latest events
 *   php dashboard/kanban_poll.php --json              machine-readable, for a web page
 *   php dashboard/kanban_poll.php --watch=2           refresh until the deck is done
 *   php dashboard/kanban_poll.php --db=run/kanban.db --events=12
 */

declare(strict_types=1);

// Notices must never land in stdout: --json output is fed straight to a browser.
ini_set('display_errors', 'stderr');
error_reporting(E_ALL);

const STAGES = ['todo', 'assets_ready', 'audio_ready', 'rendered', 'qa_review', 'done'];
const COLUMNS = 28;

$options = getopt('h', ['db::', 'json', 'watch::', 'events::', 'help']);
if (isset($options['h']) || isset($options['help'])) {
    fwrite(STDERR, "usage: kanban_poll.php [--db=PATH] [--json] [--watch[=SECS]] [--events=N]\n");
    exit(0);
}

$db = $options['db'] ?? 'run/kanban.db';
$db = realpath($db) ?: $db;
$asJson = isset($options['json']);
$events = (int) ($options['events'] ?? ($asJson ? 40 : 10));
$watch = null;
if (array_key_exists('watch', $options)) {
    $watch = is_string($options['watch']) && $options['watch'] !== '' ? (float) $options['watch'] : 2.0;
}

if (!is_file($db)) {
    fwrite(STDERR, "no board at {$db} -- start the pipeline once, or pass --db=PATH\n");
    exit(2);
}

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
    fwrite(STDERR, "cannot open {$db} read-only: {$e->getMessage()}\n");
    fwrite(STDERR, "if the last run was killed mid-write, run the pipeline once to recover the WAL\n");
    exit(3);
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

do {
    try {
        $board = readBoard($pdo, $events);
    } catch (PDOException $e) {
        fwrite(STDERR, 'read failed: ' . $e->getMessage() . "\n");
        exit(4);
    }
    echo $asJson ? json_encode($board, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES) . "\n" : renderText($board) . "\n";
    if ($board['total'] > 0 && $board['totals']['done'] === $board['total']) {
        break;  // deck is finished; nothing left to watch
    }
    if ($watch !== null) {
        usleep((int) ($watch * 1000000));
    }
} while ($watch !== null);
