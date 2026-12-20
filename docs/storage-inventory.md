# R640 storage inventory

The storage-fabric inventory ConfigMap projects declared buckets, placement classes,
R640 allocations and managed datasets. Re8ch operators reconcile these references
with observed devices and consumers in private custody. Strata validates the
result with `python scripts/storage_inventory.py < snapshot.json`. The validator
uses only stdin, writes a local JSON report and has no device or cluster access.

Supply an ordered JSON array, one canonical ID per resource. Collapse bind mounts
and aliases before export. Use opaque references for the ID, responsible owner,
cost center, monitor and recovery authority. Never include paths, credentials or
hardware identifiers. Keep both input and report outside Git. The synthetic
fixture in tests/test_storage_inventory.py specifies the fields and units.

List each physical disk with medium hdd or ssd. Reference backing IDs before
children, including every member of a RAID or multi-partition LVM allocation.
Include root and runtime filesystems, Ceph, Cube loop images, rebuildable cache,
database and retained data. Use filesystem for additional mounts. A consumer's
capacity is its logical budget. Each layer is a separate view. Only disk records
count toward raw capacity. Do not bill overlapping layers or infer RAID layout.

Set availableBytes to null when unobserved. A negative headroom means the
resource is below reserve. Review unknowns and low headroom with the named
monitor, including inode and write checks. Inventory cannot certify complete
device coverage, authorize migration or prove recovery. Check recovery authority
and an isolated restore before moving protected data. Prefer HDD placement for
rebuildable caches when the workload permits it.
