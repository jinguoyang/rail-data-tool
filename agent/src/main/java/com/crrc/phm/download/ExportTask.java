package com.crrc.phm.download;

import java.util.ArrayList;
import java.util.List;

public final class ExportTask {
    transient Settings.Line executionLine;
    public String id;
    public Query query;
    public volatile String state = "QUEUED";
    public String created;
    public String finished;
    public volatile String message = "等待处理";
    public volatile int files;
    public volatile int completedFiles;
    public volatile long inputBytes;
    public volatile long rows;
    public volatile long matched;
    public volatile long badRows;
    public volatile long outputBytes;
    public volatile String sha256;
    public List<String> missingDates = new ArrayList<>();
    public volatile boolean cancelRequested;
    @com.fasterxml.jackson.annotation.JsonInclude(com.fasterxml.jackson.annotation.JsonInclude.Include.NON_NULL)
    @com.fasterxml.jackson.annotation.JsonView(Details.class)
    public Details details;

    public static final class Details {
        public ProtocolSnapshot protocol;
        public volatile List<String> sourcePreview = java.util.Collections.emptyList();
        public volatile ScanDiagnosis scan;
        public volatile String reason;
    }

    public boolean downloadable() {
        return (matched > 0 || (query != null && "source".equals(query.format) && completedFiles > 0)) && (state.equals("SUCCEEDED") || state.equals("PARTIAL"));
    }

    public String downloadName() {
        String prefix = "source".equals(query.format) ? "original-parquet" : "parquet".equals(query.format) ? "filtered-parquet" : "raw-bin";
        return prefix + "-" + query.line.replaceAll("[^A-Za-z0-9_-]", "_") + "-" + id + ".zip";
    }
}
