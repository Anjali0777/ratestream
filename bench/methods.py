from ratestream.naive import NaiveDict, NaiveScan

METHODS = {
    "naive: json.load + scan": NaiveScan,
    "naive: json.load + dict index": NaiveDict,
}
