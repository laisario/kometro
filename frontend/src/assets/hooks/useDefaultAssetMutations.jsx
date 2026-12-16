import { enqueueSnackbar } from 'notistack';
import { useState } from 'react'
import { useMutation, useQueryClient } from 'react-query';
import 'dayjs/locale/pt-br';
import { axios } from '../../api';
import { getErrorMessage } from '../../utils/error';

const BASE_FIELDS = new Set([
  'descricao', 'modelo', 'fabricante', 'procedimento_relacionado',
  'tipo_de_servico', 'tipo_sinal', 'minimo', 'maximo', 'unidade',
  'resolucao', 'capacidade_medicao', 'unidade_capacidade',
  'preco_calibracao_no_cliente', 'preco_calibracao_no_laboratorio',
]);

const isVisibleError = (key, value) => (
  (BASE_FIELDS.has(key) || key === 'non_field_errors' || key === 'detail')
  && ((typeof value === 'string' && value.length > 0)
    || (Array.isArray(value) && value.some((message) => typeof message === 'string' && message.length > 0)))
);

function useDefaultAssetMutations(onClose, form, setInstrumentoSelecionado) {
  const [error, setError] = useState({});
  const [submitErrorMessage, setSubmitErrorMessage] = useState('');
  const [lastErrorStatus, setLastErrorStatus] = useState(null);
  const queryClient = useQueryClient();

  const clearFieldError = (field) => {
    if (lastErrorStatus !== 400 || (!Object.keys(error).length && !submitErrorMessage)) return;
    const remaining = { ...error };
    delete remaining[field];
    // A non-field validation error may depend on any of the edited fields.
    delete remaining.non_field_errors;
    delete remaining.detail;
    setError(remaining);
    if (!Object.entries(remaining).some(([key, value]) => isVisibleError(key, value))) {
      setSubmitErrorMessage('');
    }
  };

  const clearBaseWriteError = () => {
    setError({});
    setSubmitErrorMessage('');
    setLastErrorStatus(null);
  };

  const handleBaseWriteError = (failure, operation = 'criar') => {
    const responseData = failure?.response?.data;
    const status = failure?.response?.status;
    const fieldErrors = status === 400 && responseData && typeof responseData === 'object' && !Array.isArray(responseData)
      ? responseData : {};
    const hasFieldErrors = Object.entries(fieldErrors).some(([key, value]) => BASE_FIELDS.has(key) && isVisibleError(key, value));
    const message = status === 400
      ? hasFieldErrors
        ? `Não foi possível ${operation} o instrumento base. Revise os campos indicados.`
        : `Não foi possível ${operation} o instrumento base. Confira os dados e tente novamente.`
      : !failure?.response
        ? ['ECONNABORTED', 'ETIMEDOUT'].includes(failure?.code)
          ? getErrorMessage(504)
          : 'Não foi possível conectar ao servidor. Confira sua conexão e tente novamente.'
        : getErrorMessage(status);
    setError(fieldErrors);
    setLastErrorStatus(status ?? null);
    setSubmitErrorMessage(message);
    enqueueSnackbar(message, { variant: 'error' });
  };

  const createBaseInstrument = async (data) => {
    const response = await axios.post(`/instrumentos-empresa/`, data);
    return response
  }

  const updateBaseInstrument = async ({ id, data, cliente_id }) => {
    const url = cliente_id 
      ? `/instrumentos-empresa/${id}/?cliente_id=${cliente_id}`
      : `/instrumentos-empresa/${id}/`;
    const response = await axios.patch(url, data);
    return response
  }

  const deleteBaseInstrument = async ({ id, clientId }) => {
    const url = clientId 
      ? `/instrumentos-empresa/${id}/?cliente_id=${clientId}`
      : `/instrumentos-empresa/${id}/`;
    const response = await axios.delete(url);
    return response
  }

  const removeFromClient = async ({id, cliente}) => {
    const response = await axios.post(`/instrumentos-empresa/${id}/remove_from_client/`, { cliente, id, });
    return response
  }

  const assignToClient = async ({ id, cliente_id }) => {
    const response = await axios.post(`/instrumentos-empresa/${id}/assign_to_client/`, { cliente_id });
    return response
  }

  const unassignFromClient = async ({ id, cliente_id }) => {
    const response = await axios.delete(`/instrumentos-empresa/${id}/unassign_from_client/`, { data: { cliente_id } });
    return response
  }


  const { 
    mutate: mutateCreate, 
    isLoading: isLoadingCreate, 
  } = useMutation({
    mutationFn: createBaseInstrument,
    onMutate: clearBaseWriteError,
    onSuccess: (novoInstrumento) => {
      queryClient.invalidateQueries({ queryKey: ['instrumentos-empresa'] })
      form.reset()
      setInstrumentoSelecionado(novoInstrumento?.data);
      onClose()
      enqueueSnackbar('Instrumento criado com sucesso!', {
        variant: 'success'
      });
    },
    onError: (failure) => handleBaseWriteError(failure),
  })

  const { 
    mutate: mutateUpdate, 
    isLoading: isLoadingUpdate, 
  } = useMutation({
    mutationFn: updateBaseInstrument,
    onMutate: clearBaseWriteError,
    onSuccess: (instrumentoAtualizado) => {
      queryClient.invalidateQueries({ queryKey: ['instrumentos-empresa'] })
      form.reset()
      setInstrumentoSelecionado(instrumentoAtualizado?.data);
      onClose()
      enqueueSnackbar('Instrumento atualizado com sucesso!', {
        variant: 'success'
      });
    },
    onError: (failure) => handleBaseWriteError(failure, 'salvar'),
  })

  const { 
    mutate: mutateDelete, 
    isLoading: isLoadingDelete, 
  } = useMutation({
    mutationFn: deleteBaseInstrument,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['instrumentos-empresa'] })
      form.reset()
      setInstrumentoSelecionado(null);
      onClose()
      enqueueSnackbar('Instrumento excluído com sucesso!', {
        variant: 'success'
      });
    },
    onError: (erro) => {
      setError(erro?.response?.data)
      enqueueSnackbar(getErrorMessage(erro?.response?.status), {
        variant: 'error'
      });
    }
  })

  const { 
    mutate: mutateRemoveFromClient, 
    isLoading: isLoadingRemove, 
  } = useMutation({
    mutationFn: removeFromClient,
    onSuccess: (response) => {
      queryClient.invalidateQueries({ queryKey: ['instrumentos-empresa'] })
      onClose()
      enqueueSnackbar('Instrumento removido da sua lista!', {
        variant: 'success'
      });
    },
    onError: (erro) => {
      setError(erro?.response?.data)
      enqueueSnackbar(getErrorMessage(erro?.response?.status), {
        variant: 'error'
      });
    }
  })

  const { 
    mutate: mutateAssignToClient, 
    isLoading: isLoadingAssign, 
  } = useMutation({
    mutationFn: assignToClient,
    onSuccess: (response) => {
      queryClient.invalidateQueries({ queryKey: ['instrumentos-empresa'] })
      enqueueSnackbar(response?.data?.detail || 'Instrumento atribuído ao cliente com sucesso!', {
        variant: 'success'
      });
    },
    onError: (erro) => {
      setError(erro?.response?.data)
      enqueueSnackbar(getErrorMessage(erro?.response?.status), {
        variant: 'error'
      });
    }
  })

  const { 
    mutate: mutateUnassignFromClient, 
    isLoading: isLoadingUnassign, 
  } = useMutation({
    mutationFn: unassignFromClient,
    onSuccess: (response) => {
      queryClient.invalidateQueries({ queryKey: ['instrumentos-empresa'] })
      enqueueSnackbar(response?.data?.detail || 'Instrumento desatribuído do cliente com sucesso!', {
        variant: 'success'
      });
    },
    onError: (erro) => {
      setError(erro?.response?.data)
      enqueueSnackbar(getErrorMessage(erro?.response?.status), {
        variant: 'error'
      });
    }
  })

  return {
    mutateCreateDefaultAsset: mutateCreate,
    isLoadingCreateDefaultAsset: isLoadingCreate,
    mutateUpdateDefaultAsset: mutateUpdate,
    isLoadingUpdateDefaultAsset: isLoadingUpdate,
    mutateDeleteDefaultAsset: mutateDelete,
    isLoadingDeleteDefaultAsset: isLoadingDelete,
    mutateRemoveFromClient: mutateRemoveFromClient,
    isLoadingRemoveFromClient: isLoadingRemove,
    mutateAssignToClient: mutateAssignToClient,
    isLoadingAssignToClient: isLoadingAssign,
    mutateUnassignFromClient: mutateUnassignFromClient,
    isLoadingUnassignFromClient: isLoadingUnassign,
    errorDefaultAsset: error,
    submitErrorMessage,
    clearFieldError,
    setError,
  }
}

export default useDefaultAssetMutations
