"""Poll Life360 separately from Nora so authentication challenges do not interrupt local reads.
Record only advancing fixes. The processes share a database and client library but can fail
independently."""
