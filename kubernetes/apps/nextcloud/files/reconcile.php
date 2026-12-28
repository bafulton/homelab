<?php
// Brings Nextcloud's apps, sharing settings, Pocket ID provider and external
// storage mounts in line with the chart (desired.json), on every start of the
// app container (the before-starting hook). Runs as www-data through occ.
//
// Secrets never reach a command line or the log: the OIDC client secret is
// read by occ from its file, and SMB passwords travel only in a short-lived
// import file in memory. See README.md ("Start-up reconciliation").

declare(strict_types=1);

const OCC = '/var/www/html/occ';
const DESIRED = '/etc/nextcloud-homelab/desired.json';
const SMB_SECRETS = '/var/run/nextcloud-smb';
const WORK = '/run/nextcloud-reconcile';
const SMB_CLASS = '\\OCA\\Files_External\\Lib\\Storage\\SMB';

function say(string $message): void {
    fwrite(STDOUT, "reconcile: $message\n");
}

function fail(string $message): never {
    fwrite(STDERR, "reconcile: $message\n");
    exit(1);
}

// Runs occ with an argument vector, never through a shell. Returns stdout.
function occ(string ...$args): string {
    $process = proc_open(
        array_merge(['php', OCC, '--no-interaction', '--no-ansi'], $args),
        [1 => ['pipe', 'w'], 2 => ['pipe', 'w']],
        $pipes,
    );
    if (!is_resource($process)) {
        fail('could not start occ ' . $args[0]);
    }
    $out = stream_get_contents($pipes[1]);
    $err = stream_get_contents($pipes[2]);
    fclose($pipes[1]);
    fclose($pipes[2]);
    if (proc_close($process) !== 0) {
        // occ output can quote configuration, so report only the command.
        fail('occ ' . $args[0] . ' failed' . ($err === '' ? '' : ': ' . trim(strtok($err, "\n"))));
    }
    return $out;
}

function secret(string $path): string {
    $value = @file_get_contents($path);
    if ($value === false || trim($value) === '') {
        fail("missing secret $path");
    }
    return trim($value);
}

$desired = json_decode((string) file_get_contents(DESIRED), true, flags: JSON_THROW_ON_ERROR);

// Apps. user_oidc is copied into custom_apps by the hook before this runs.
foreach ($desired['apps']['enable'] as $app) {
    occ('app:enable', $app);
}
$installed = json_decode(occ('app:list', '--output=json'), true, flags: JSON_THROW_ON_ERROR);
foreach ($desired['apps']['disable'] as $app) {
    if (isset($installed['enabled'][$app])) {
        occ('app:disable', $app);
        say("disabled $app");
    }
}

// App settings: sharing, background jobs, default quota and the like.
foreach ($desired['appConfig'] as $app => $keys) {
    foreach ($keys as $key => $value) {
        occ('config:app:set', $app, $key, '--value=' . $value);
    }
}
occ('background:cron');

// Pocket ID. Accounts are keyed by the stable `sub`, not the username.
$oidc = $desired['oidc'];
occ(
    'user_oidc:provider', $oidc['identifier'],
    '--clientid=' . $oidc['clientId'],
    '--clientsecret-file=' . $oidc['clientSecretFile'],
    '--discoveryuri=' . $oidc['discoveryUri'],
    '--scope=openid email profile',
    '--unique-uid=0',
    '--mapping-uid=sub',
    '--mapping-display-name=name',
    '--mapping-email=email',
    '--check-bearer=0',
    '--bearer-provisioning=0',
    '--send-id-token-hint=1',
);
say('provider ' . $oidc['identifier'] . ' configured');

// External storage. Each person's mounts are admin mounts applicable to that
// person alone, with a stored login (password::password), so share links and
// background scans work without anyone signed in.
$want = [];
foreach ($desired['people'] as $person) {
    foreach ($person['mounts'] as $mount) {
        $want[$mount['path'] . "\0" . $person['uid']] = [
            'mount_point' => $mount['path'],
            'storage' => SMB_CLASS,
            'authentication_type' => 'password::password',
            'configuration' => [
                'host' => $desired['smb']['host'],
                'share' => 'svc-' . $mount['login'],
                'root' => '/Files',
                'domain' => '',
                'user' => $mount['login'],
                'password' => secret(SMB_SECRETS . '/' . $mount['login']),
            ],
            'options' => [
                'readonly' => (bool) $mount['readOnly'],
                'enable_sharing' => true,
                // Re-check a folder's contents on each direct access, so
                // Finder and Syncthing changes show when a folder is opened.
                'filesystem_check_changes' => 1,
                'previews' => true,
                'encoding_compatibility' => false,
            ],
            'applicable_users' => [$person['uid']],
            'applicable_groups' => [],
        ];
    }
}

function same(array $have, array $want): bool {
    if ($have['mount_point'] !== $want['mount_point']
        || ltrim($have['storage'], '\\') !== ltrim($want['storage'], '\\')
        || $have['authentication_type'] !== $want['authentication_type']
        || $have['applicable_users'] !== $want['applicable_users']
        || $have['applicable_groups'] !== $want['applicable_groups']) {
        return false;
    }
    foreach ($want['configuration'] as $key => $value) {
        if ((string) ($have['configuration'][$key] ?? '') !== (string) $value) {
            return false;
        }
    }
    foreach ($want['options'] as $key => $value) {
        if (($have['options'][$key] ?? null) != $value) {
            return false;
        }
    }
    return true;
}

// --show-password returns stored passwords so a rotated login is noticed.
// The output stays in this process.
$have = json_decode(occ('files_external:list', '--output=json', '--show-password'), true, flags: JSON_THROW_ON_ERROR);
$create = $want;
foreach ($have as $mount) {
    sort($mount['applicable_users']);
    sort($mount['applicable_groups']);
    $key = $mount['mount_point'] . "\0" . implode(',', $mount['applicable_users']);
    if (isset($create[$key]) && same($mount, $create[$key])) {
        unset($create[$key]);
        continue;
    }
    // Not wanted, or changed: removed here and re-created below. Removing a
    // mount leaves its files on the drive; links on it stop working.
    occ('files_external:delete', '--yes', (string) $mount['mount_id']);
    say('removed mount ' . $mount['mount_id'] . ' at ' . $mount['mount_point']);
}

if ($create) {
    if (!is_dir(WORK) && !mkdir(WORK, 0700, true)) {
        fail('no working directory ' . WORK);
    }
    $file = WORK . '/mounts.json';
    umask(0077);
    file_put_contents($file, json_encode(array_values($create), JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES));
    try {
        occ('files_external:import', $file);
    } finally {
        unlink($file);
    }
    foreach ($create as $mount) {
        say('mounted ' . $mount['configuration']['share'] . ' at ' . $mount['mount_point']
            . ' for ' . $mount['applicable_users'][0] . ($mount['options']['readonly'] ? ' (read-only)' : ''));
    }
}
say(count($want) . ' mounts in place');
