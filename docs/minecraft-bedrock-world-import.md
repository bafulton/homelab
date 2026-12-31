# Import a Bedrock world into a Minecraft server

These steps convert a Bedrock world, such as one exported from an iPad, to
Java Edition. They then replace the world on an existing Gameplane Minecraft
server. The old world stays on the server's volume until someone deletes it.

**Converted:** blocks, builds, chest contents, biomes and the Nether.

**Lost:** every entity, meaning mobs, animals, pets, villagers, minecarts,
boats, leads, dropped items and XP orbs. Tell the
player before you swap.

## 1. Find the world and the server

- A Bedrock export is a folder with a random name, such as
  `~/Desktop/R56J8lQ4FbU=`. It holds `level.dat`, `levelname.txt` and a `db/`
  folder. Note any trailing `=`: it belongs to the name. `levelname.txt` gives
  the world's in-game name.
- List the servers and pick the one to replace:

  ```sh
  kubectl -n gameplane-games get gameservers
  ```

- Read the server's Minecraft version from a running server. If it's
  asleep, start step 3 first and read the same file from the swap pod.

  ```sh
  kubectl -n gameplane-games exec <server>-0 -c game -- cat /data/.paper.env
  ```

  The world folder is `/data/world`, unless the server's `LEVEL` setting
  names another one.

## 2. Convert with Chunker

Work in a scratch directory, never in the export itself.

```sh
S=<scratch dir>
mkdir -p $S/chunker && cd $S/chunker
gh release download -R HiveGamesOSS/Chunker -p 'chunker-cli-mac-arm64.app.zip' --clobber
unzip -q -o chunker-cli-mac-arm64.app.zip
xattr -dr com.apple.quarantine chunker-cli.app
B=$S/chunker/chunker-cli.app/Contents/MacOS/chunker-cli

mkdir -p $S/convert && cp -R "<export folder>" $S/convert/input
"$B" -i $S/convert/input -o $S/convert/x -f NOPE 2>&1 | grep -o 'JAVA_[0-9_]*' | tail -5
```

The last command fails on purpose, and lists the Java formats this Chunker
can write. Pick the one matching the server's version, such as `JAVA_26_3`
for 26.3. Never pick a newer version than the server's: a server upgrades an
older world, but refuses to load a newer one. If the exact version isn't
listed, pick the newest one below it.

```sh
cd $S/convert
"$B" -i input -o world -f JAVA_26_3 > chunker.log 2>&1; echo exit=$?
grep -c -i -E 'error|exception' chunker.log
test -f world/level.dat && find world -name '*.mca' | wc -l
tar -cf new-world.tar world
```

A good conversion exits 0, logs no errors, and has region (`.mca`) files.
"Missing entity mapping" lines are the lost entities. "Missing item mapping"
lines are items with no Java equivalent. Both are expected.

## 3. Swap the world

Suspend the server. Idle sleep isn't enough: a sleeping server, with phase
`Suspended` but `spec.suspend: false`, wakes when anyone joins.

```sh
NS=gameplane-games SERVER=<server> DATE=$(date +%F)
kubectl -n $NS patch gameserver $SERVER --type merge -p '{"spec":{"suspend":true}}'
kubectl -n $NS wait --for=delete pod/$SERVER-0 --timeout=180s
```

Mount the world's volume, `<server>-data`, in a temporary pod that runs as
the game's user:

```sh
cat <<EOF | kubectl apply -f -
apiVersion: v1
kind: Pod
metadata:
  name: world-swap
  namespace: $NS
spec:
  restartPolicy: Never
  securityContext: { runAsUser: 1000, runAsGroup: 1000, fsGroup: 1000 }
  containers:
    - name: swap
      image: busybox:1.38.0
      command: [sleep, "1800"]
      volumeMounts: [{ name: data, mountPath: /data }]
  volumes:
    - name: data
      persistentVolumeClaim: { claimName: $SERVER-data }
EOF
kubectl -n $NS wait --for=condition=Ready pod/world-swap --timeout=300s
kubectl -n $NS exec world-swap -- sh -c 'cd /data && ls && du -sh world* && df -h /data'
```

Check that the volume has room for both worlds. Then copy the new world in,
keeping the old one as `world.pre-<date>`:

```sh
kubectl -n $NS cp $S/convert/new-world.tar world-swap:/data/new-world.tar -c swap
kubectl -n $NS exec world-swap -- sh -euc "cd /data
test -f new-world.tar && test ! -e world.pre-$DATE
rm -f world/session.lock
mv world world.pre-$DATE
tar -xf new-world.tar
test -f world/level.dat
rm new-world.tar
sync"
kubectl -n $NS delete pod world-swap --wait
kubectl -n $NS patch gameserver $SERVER --type merge -p '{"spec":{"suspend":false}}'
```

## 4. Check the server

```sh
kubectl -n $NS wait --for=condition=Ready gameserver/$SERVER --timeout=420s
kubectl -n $NS logs $SERVER-0 -c game --tail=400 | grep -E 'ERROR|Exception|Done \('
kubectl -n $NS exec $SERVER-0 -c game -- rcon-cli seed
```

The log should show `Done (...)` with no errors, and the seed should differ
from the old world's. The first start takes longer than usual while Paper
upgrades the world. Ask the player to join and check their builds.

Then delete the scratch directory. Leave `world.pre-<date>` in place until
the player confirms the new world. To roll back, repeat step 3, moving
`world` aside and renaming `world.pre-<date>` back to `world`.

## Bedrock players

Bedrock players reach the server through Geyser, which has to speak the same
Java version as the servers. If they see "This server does not support Java
Edition ...", see "Geyser and Paper versions" in
`kubernetes/apps/minecraft-gateway/README.md`.
