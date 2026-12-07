package main

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"

	core "k8s.io/api/core/v1"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
)

func TestPodBucketMatchesPython(t *testing.T) {
	waiting := func(phase core.PodPhase, reason string) *core.Pod {
		return &core.Pod{Status: core.PodStatus{Phase: phase, ContainerStatuses: []core.ContainerStatus{
			{State: core.ContainerState{Waiting: &core.ContainerStateWaiting{Reason: reason}}},
		}}}
	}
	deleted := &core.Pod{ObjectMeta: meta.ObjectMeta{DeletionTimestamp: &meta.Time{}}, Status: core.PodStatus{Phase: core.PodRunning}}
	for _, c := range []struct {
		pod  *core.Pod
		want string
	}{
		{&core.Pod{Status: core.PodStatus{Phase: core.PodRunning}}, "running"},
		{&core.Pod{Status: core.PodStatus{Phase: core.PodSucceeded}}, "done"},
		{&core.Pod{Status: core.PodStatus{Phase: core.PodFailed}}, "failed"},
		{&core.Pod{}, "failed"}, // no phase: Python's pod_bucket("") is "failed" too
		{waiting(core.PodRunning, "CrashLoopBackOff"), "failed"},
		{waiting(core.PodPending, "ContainerCreating"), "pending"},
		{waiting(core.PodPending, "Init:0/1"), "pending"},
		{deleted, "pending"},
	} {
		if got := podBucket(c.pod); got != c.want {
			t.Errorf("podBucket(%+v) = %q, want %q", c.pod.Status, got, c.want)
		}
	}
}

func TestHandlePagesAndDropsClientAfterFailure(t *testing.T) {
	fail := false
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if fail {
			w.WriteHeader(http.StatusUnauthorized)
			fmt.Fprint(w, `{"kind":"Status","apiVersion":"v1","status":"Failure","reason":"Unauthorized","code":401}`)
			return
		}
		if r.URL.Query().Get("continue") == "" {
			fmt.Fprint(w, `{"kind":"PodList","apiVersion":"v1","metadata":{"continue":"two"},"items":[
				{"metadata":{"name":"a","namespace":"x"},"spec":{"nodeName":"n1"},"status":{"phase":"Running"}}]}`)
			return
		}
		fmt.Fprint(w, `{"kind":"PodList","apiVersion":"v1","metadata":{},"items":[
			{"metadata":{"name":"b","namespace":"y"},"spec":{"nodeName":"n1"},"status":{"phase":"Pending"}},
			{"metadata":{"name":"c","namespace":"y"},"spec":{"nodeName":"n1"},"status":{"phase":"Succeeded"}}]}`)
	}))
	defer api.Close()
	kubeconfig := filepath.Join(t.TempDir(), "config")
	config := fmt.Sprintf("apiVersion: v1\nkind: Config\ncurrent-context: fake\nclusters: [{name: fake, cluster: {server: %q}}]\n"+
		"contexts: [{name: fake, context: {cluster: fake, user: fake}}]\nusers: [{name: fake, user: {}}]\n", api.URL)
	if err := os.WriteFile(kubeconfig, []byte(config), 0o600); err != nil {
		t.Fatal(err)
	}
	req := request{Version: protocol, ID: 1, Kubeconfig: kubeconfig, Context: "fake", PageSize: 1}

	out := handle(context.Background(), req)
	if out.Error != "" || out.Summary == nil {
		t.Fatalf("handle: %+v", out)
	}
	s := out.Summary
	if s.Pages != 2 || s.Counts["pods"] != 3 || s.Counts["running"] != 1 || s.Counts["pending"] != 1 ||
		s.Namespaces["y"] != 2 || s.Nodes["n1"] != 2 || len(s.Problems["pending"]) != 1 {
		t.Fatalf("summary: %+v", s)
	}
	if _, ok := clients.Load(clientKey(req)); !ok {
		t.Fatal("client not cached after a successful read")
	}

	fail = true
	out = handle(context.Background(), req)
	if out.Status != http.StatusUnauthorized {
		t.Fatalf("status = %d, want 401", out.Status)
	}
	if _, ok := clients.Load(clientKey(req)); ok {
		t.Fatal("client still cached after a failed read")
	}
}

func TestClientKeyIgnoresExecEnvOrder(t *testing.T) {
	a := request{Context: "c", ExecEnv: map[string]string{"A": "1", "B": "2"}}
	b := request{Context: "c", ExecEnv: map[string]string{"B": "2", "A": "1"}}
	if clientKey(a) != clientKey(b) {
		t.Fatal("same environment, different keys")
	}
	if clientKey(a) == clientKey(request{Context: "c"}) {
		t.Fatal("different environment, same key")
	}
}
