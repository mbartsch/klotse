package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"io"
	"log"
	"os"
	"sort"
	"strings"
	"sync"
	"time"

	core "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
	coreclient "k8s.io/client-go/kubernetes/typed/core/v1"
	"k8s.io/client-go/rest"
	"k8s.io/client-go/tools/clientcmd"
	clientapi "k8s.io/client-go/tools/clientcmd/api"
)

const (
	protocol    = 1
	maxProblems = 500
	maxResponse = 32 << 20
)

type request struct {
	Version    int
	ID         int
	Kubeconfig string
	Context    string
	Namespace  string
	PageSize   int64
	ExecEnv    map[string]string
}

type summary struct {
	Counts     map[string]int        `json:"counts"`
	Problems   map[string][]core.Pod `json:"problems"`
	Namespaces map[string]int        `json:"namespaces"`
	Nodes      map[string]int        `json:"nodes"`
	Pages      int                   `json:"pages"`
}

type response struct {
	Version int      `json:"version"`
	ID      int      `json:"id"`
	Summary *summary `json:"summary,omitempty"`
	Error   string   `json:"error,omitempty"`
	Status  int32    `json:"status,omitempty"`
}

func podBucket(pod *core.Pod) string {
	status := string(pod.Status.Phase)
	for _, container := range pod.Status.ContainerStatuses {
		if waiting := container.State.Waiting; waiting != nil && waiting.Reason != "" {
			status = waiting.Reason
			break
		}
	}
	if pod.DeletionTimestamp != nil {
		status = "Terminating"
	}
	switch status {
	case "Running":
		return "running"
	case "Pending", "ContainerCreating", "PodInitializing", "Terminating":
		return "pending"
	case "Succeeded", "Completed":
		return "done"
	}
	if strings.HasPrefix(status, "Init:") {
		return "pending"
	}
	return "failed"
}

func summarize(ctx context.Context, pods coreclient.PodInterface, pageSize int64) (*summary, error) {
	out := &summary{
		Counts:     map[string]int{"pods": 0, "running": 0, "pending": 0, "failed": 0},
		Problems:   map[string][]core.Pod{"pending": {}, "failed": {}},
		Namespaces: make(map[string]int),
		Nodes:      make(map[string]int),
	}
	options := meta.ListOptions{Limit: pageSize}
	for {
		page, err := pods.List(ctx, options)
		if err != nil {
			return nil, err
		}
		out.Pages++
		for _, pod := range page.Items {
			out.Counts["pods"]++
			out.Namespaces[pod.Namespace]++
			if pod.Spec.NodeName != "" && pod.Status.Phase != core.PodSucceeded && pod.Status.Phase != core.PodFailed {
				out.Nodes[pod.Spec.NodeName]++
			}
			bucket := podBucket(&pod)
			if bucket != "done" {
				out.Counts[bucket]++
			}
			if kept, ok := out.Problems[bucket]; ok && len(kept) < maxProblems {
				out.Problems[bucket] = append(kept, pod)
			}
		}
		if page.Continue == "" {
			return out, nil
		}
		options.Continue = page.Continue
	}
}

// clients keeps one client per kubeconfig, context and exec environment; an entry is dropped when its read fails,
// so a refreshed sign-in (a rewritten kubeconfig) is picked up by the next request.
var clients sync.Map

func clientKey(req request) string {
	names := make([]string, 0, len(req.ExecEnv))
	for name := range req.ExecEnv {
		names = append(names, name)
	}
	sort.Strings(names)
	key := req.Kubeconfig + "\x00" + req.Context
	for _, name := range names {
		key += "\x00" + name + "=" + req.ExecEnv[name]
	}
	return key
}

func clientFor(req request) (coreclient.CoreV1Interface, string, error) {
	key := clientKey(req)
	if cached, ok := clients.Load(key); ok {
		return cached.(coreclient.CoreV1Interface), key, nil
	}
	cfg, problem := restConfig(req)
	if problem != "" {
		return nil, key, errors.New(problem)
	}
	client, err := coreclient.NewForConfig(cfg)
	if err != nil {
		return nil, key, errors.New("Go overview could not initialize the Kubernetes client")
	}
	cached, _ := clients.LoadOrStore(key, coreclient.CoreV1Interface(client))
	return cached.(coreclient.CoreV1Interface), key, nil
}

func restConfig(req request) (*rest.Config, string) {
	rules := clientcmd.NewDefaultClientConfigLoadingRules()
	rules.ExplicitPath = req.Kubeconfig
	loader := clientcmd.NewNonInteractiveDeferredLoadingClientConfig(rules, &clientcmd.ConfigOverrides{CurrentContext: req.Context})
	cfg, err := loader.ClientConfig()
	if err != nil {
		return nil, "Go overview could not load kubeconfig for the selected context"
	}
	if cfg.ExecProvider != nil && len(req.ExecEnv) != 0 {
		env := cfg.ExecProvider.Env[:0]
		for _, entry := range cfg.ExecProvider.Env {
			if _, overridden := req.ExecEnv[entry.Name]; !overridden {
				env = append(env, entry)
			}
		}
		for name, value := range req.ExecEnv {
			env = append(env, clientapi.ExecEnvVar{Name: name, Value: value})
		}
		cfg.ExecProvider.Env = env
	}
	cfg.Timeout = 30 * time.Second
	return cfg, ""
}

func handle(ctx context.Context, req request) response {
	out := response{Version: protocol, ID: req.ID}
	if req.Version != protocol || req.Context == "" || req.PageSize <= 0 {
		out.Error = "Invalid Go overview request"
		return out
	}
	client, key, err := clientFor(req)
	if err != nil {
		log.Printf("request %d, context %q: %v", req.ID, req.Context, err)
		out.Error = err.Error()
		return out
	}
	ctx, cancel := context.WithTimeout(ctx, 120*time.Second)
	defer cancel()
	out.Summary, err = summarize(ctx, client.Pods(req.Namespace), req.PageSize)
	if err != nil {
		clients.Delete(key)
		log.Printf("request %d, context %q: list Pods: %v", req.ID, req.Context, err)
		out.Error = "Go overview could not list Pods"
		var status *apierrors.StatusError
		if errors.As(err, &status) {
			out.Status = status.ErrStatus.Code
		}
	}
	return out
}

func serve(input io.Reader, output io.Writer) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	scanner := bufio.NewScanner(input)
	scanner.Buffer(make([]byte, 4096), 1<<20)
	var write sync.Mutex
	slots := make(chan struct{}, 2)
	for scanner.Scan() {
		var req request
		if json.Unmarshal(scanner.Bytes(), &req) != nil {
			return
		}
		slots <- struct{}{}
		go func() {
			defer func() { <-slots }()
			result := handle(ctx, req)
			line, err := json.Marshal(result)
			if err != nil || len(line) > maxResponse {
				line, _ = json.Marshal(response{Version: protocol, ID: req.ID, Error: "Go overview response exceeded its limit"})
			}
			write.Lock()
			defer write.Unlock()
			if _, err := output.Write(append(line, '\n')); err != nil {
				cancel()
			}
		}()
	}
}

func main() {
	serve(os.Stdin, os.Stdout)
}
