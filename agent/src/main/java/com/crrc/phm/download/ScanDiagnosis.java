package com.crrc.phm.download;

public final class ScanDiagnosis {
    public volatile Long earliest;
    public volatile Long latest;
    public volatile long outsideTime;
    public volatile long otherVehicle;
    public volatile long otherType;
    public volatile long otherPackage;

    Query.Match record(Query query, Header header, long from, long until) {
        if (earliest == null || header.time < earliest) earliest = header.time;
        if (latest == null || header.time > latest) latest = header.time;
        Query.Match match = query.filter(header, from, until);
        switch (match) {
            case TIME: outsideTime++; break;
            case VEHICLE: otherVehicle++; break;
            case TYPE: otherType++; break;
            case PACKAGE: otherPackage++; break;
            default: break;
        }
        return match;
    }

    String explainNoMatch(long rows) {
        if (rows == 0) return "Parquet 文件中没有报文记录，请核对备份数据";
        if (earliest == null) return "扫描到的报文均无法按当前包头识别，请核对线路、包头协议和所选文件";
        if (otherPackage > 0) return "符合前面条件的报文中没有所填包序号，请检查或清空包序号";
        if (otherType > 0) return "符合时间和车辆条件的报文中没有所填类型码，请检查或清空报文类型";
        if (otherVehicle > 0) return "所选时间内没有匹配的车辆，请检查车号或清空车辆筛选";
        return "没有可识别报文落在所选时间段内，请核对报文时间及补传数据所在目录";
    }
}
