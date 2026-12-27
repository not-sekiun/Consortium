package connection

import "fmt"

type TaskLaunchMessage struct {
	TaskID    string         `json:"task_id"`
	Command   string         `json:"command"`
	Arguments map[string]any `json:"arguments"`
	Data      map[string]any `json:"data"`
	Payload   []byte         `json:"-"`
}

type TaskInputMessage struct {
	TaskID  string         `json:"task_id"`
	Data    map[string]any `json:"data"`
	Payload []byte         `json:"-"`
}

type TaskOutputMessage struct {
	TaskID  string         `json:"task_id"`
	Success bool           `json:"success"`
	Message string         `json:"message"`
	Data    map[string]any `json:"data"`
}

type TaskPreemptedError struct {
	Launch TaskLaunchMessage
}

func (e *TaskPreemptedError) Error() string {
	return fmt.Sprintf("task preempted by incoming launch message %s", e.Launch.TaskID)
}

type HTTPError struct {
	StatusCode int
	Status     string
	URL        string
}

func (e *HTTPError) Error() string {
	return fmt.Sprintf("HTTP %d (%s) for %s", e.StatusCode, e.Status, e.URL)
}
