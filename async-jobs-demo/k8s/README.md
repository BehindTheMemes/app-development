# Конвертация Docker Compose в Kubernetes

В рамках дополнительного задания выполнена конвертация
исходного Docker Compose из ДЗ-10 в манифесты Kubernetes
с помощью **Kompose 1.39.0**.

Исходный проект включает три сервиса — API, worker и RabbitMQ.

Конвертация относится к версии ДЗ-10. Для развёртывания
текущей версии приложения с Transactional Outbox дополнительно
потребуется настройка PostgreSQL.

## 1. Выполнение конвертации

Исходная конфигурация — [compose-original.yml](compose-original.yml).

Команда выполняется из корневой директории проекта:

```bash
kompose convert -f k8s/compose-original.yml -o k8s/generated/
```

После автоматической конвертации в манифесты внесены
ручные изменения. Повторная конвертация в ту же директорию
может их перезаписать.

## 2. Результаты конвертации

Сформировано семь манифестов Kubernetes — три Deployment,
два Service и два PersistentVolumeClaim.

| Файл | Назначение |
|---|---|
| [api-deployment.yaml](generated/api-deployment.yaml) | Развёртывание сервиса A |
| [api-service.yaml](generated/api-service.yaml) | Сетевой доступ к API |
| [rabbitmq-deployment.yaml](generated/rabbitmq-deployment.yaml) | Развёртывание RabbitMQ |
| [rabbitmq-service.yaml](generated/rabbitmq-service.yaml) | Доступ к AMQP и Management UI |
| [rabbitmq-data-persistentvolumeclaim.yaml](generated/rabbitmq-data-persistentvolumeclaim.yaml) | Хранение данных RabbitMQ |
| [worker-deployment.yaml](generated/worker-deployment.yaml) | Развёртывание сервиса B |
| [worker-data-persistentvolumeclaim.yaml](generated/worker-data-persistentvolumeclaim.yaml) | Хранение кэша обработанных задач |

## 3. Что перенеслось автоматически

| Docker Compose | Kubernetes |
|---|---|
| Описание сервисов | Deployment |
| Переменные окружения `environment` | `env` |
| Опубликованные порты | Service |
| Именованные тома `volumes` | PersistentVolumeClaim |
| Монтирование томов | `volumeMounts` |
| Политика перезапуска | `restartPolicy` |

Каждый сервис представлен отдельным Deployment с одной репликой.

Для RabbitMQ и worker сформированы PVC объёмом 100Mi
с режимом доступа ReadWriteOnce и точками монтирования
`/var/lib/rabbitmq` и `/data` соответственно.

Для worker отдельный Service не требуется, поскольку
он самостоятельно устанавливает соединение с RabbitMQ
и не предоставляет входящий сетевой интерфейс.

## 4. Что потребовало ручной настройки

### 4.1. Docker-образы

В Docker Compose сервисы собираются локально с помощью `build`.
Для Kubernetes указаны имена предварительно подготовленных
образов и политика их загрузки.

| Компонент | Docker-образ | imagePullPolicy |
|---|---|---|
| api | async-jobs-api:hw10 | IfNotPresent |
| worker | async-jobs-worker:hw10 | IfNotPresent |
| rabbitmq | rabbitmq:3.13-management | По умолчанию |

Для развёртывания необходимо обеспечить доступность образов
в Kubernetes-кластере.

### 4.2. Порты Service

Для сетевых сервисов уточнены имена портов, протоколы,
тип Service и соответствие `port` и `targetPort`.

| Service | Имя порта | port | targetPort |
|---|---|---:|---:|
| api | http | 8000 | 8000 |
| rabbitmq | amqp | 5672 | 5672 |
| rabbitmq | management | 15672 | 15672 |

Оба Service используют тип `ClusterIP` и протокол TCP.
Селекторы соответствуют меткам Pod в Deployment.

### 4.3. Проверки состояния

Вместо единого механизма `healthcheck` Docker Compose
в итоговых манифестах настроены две проверки Kubernetes.

- `readinessProbe` — проверка готовности принимать трафик.
- `livenessProbe` — проверка работоспособности контейнера
  с возможностью его перезапуска.

| Компонент | Способ проверки | Начальная задержка readiness / liveness | Период readiness / liveness |
|---|---|---|---|
| API | HTTP GET `/health`, порт 8000 | 5 / 15 сек. | 5 / 10 сек. |
| RabbitMQ | `rabbitmq-diagnostics -q ping` | 10 / 30 сек. | 10 / 15 сек. |

Для worker отдельные пробы не настроены.

### 4.4. Зависимости сервисов — depends_on

В исходном Docker Compose запуск API и worker зависел
от успешной проверки состояния RabbitMQ.

```yaml
depends_on:
  rabbitmq:
    condition: service_healthy
```

В Kubernetes отсутствует прямой аналог `depends_on`
для независимых Deployment. Компоненты могут запускаться
одновременно и становиться доступными в разное время.

Готовность RabbitMQ определяется с помощью `readinessProbe`,
а временная недоступность брокера обрабатывается механизмом
повторного подключения на уровне приложения.

### 4.5. Внешний доступ

В Docker Compose порты публикуются непосредственно на хосте.
В Kubernetes созданные Service типа `ClusterIP` доступны
внутри кластера.

Для локального доступа используется `port-forward`.

```bash
kubectl port-forward service/api 8000:8000
```

```bash
kubectl port-forward service/rabbitmq 15672:15672
```

Команды запускаются в отдельных терминалах.

После перенаправления портов доступны:

- Swagger UI — http://localhost:8000/docs
- RabbitMQ Management — http://localhost:15672

Для постоянного внешнего доступа могут использоваться
NodePort, LoadBalancer или Ingress для HTTP-трафика.

## 5. Проверка манифестов

Для проверки необходимы kubectl, настроенный Kubernetes-кластер,
доступные Docker-образы и подходящее постоянное хранилище.

Проверка конфигурации без создания ресурсов:

```bash
kubectl apply --dry-run=server -f k8s/generated/
```

Развёртывание приложения:

```bash
kubectl apply -f k8s/generated/
```

Проверка состояния ресурсов:

```bash
kubectl get deployments
kubectl get pods
kubectl get services
kubectl get pvc
```

При успешном развёртывании ожидается наличие трёх Pod
в состоянии Running и готовности 1/1, двух Service приложения
и двух PersistentVolumeClaim в состоянии Bound.