from ratestream.naive import NaiveDict, NaiveScan
from ratestream.stream import StreamIndex

METHODS = {
    "naive: json.load + scan": NaiveScan,
    "naive: json.load + dict index": NaiveDict,
    "ratestream: stream + validate + columnar index": StreamIndex,
}
